"""研发工作台——本地工作区（文件树 / 读写 / 条目操作 / git 状态）。

「本地」= 本机目录：对话级工作目录（root 查询参数，本机绝对路径）经
WORKSPACE_LOCAL_ROOTS 白名单锚定（默认用户主目录）；未指定 root 时回落
平台沙箱工作区（每租户每用户一个根，惰性初始化）。所有路径经
workspace_fs 消毒锚定，ValueError 统一转 400。

权限模型：本地工作台是登录成员的本地能力（与 Agent 对话同级），路由仅要求
登录 + 有效租户成员（load_tenant_context 无权限点）；写/发布等敏感动作
照常写 activity_events 审计。
"""
import os
from pathlib import Path

from fastapi import APIRouter, Body, Depends, HTTPException, Query

import storage
import workspace_dev
import workspace_fs
import workspace_git
import workspace_publish
from deps import get_current_user, load_tenant_context, log_activity

router = APIRouter(prefix="/api/tenants/{tenant_id}", tags=["workspace"])


def _bad_request(exc: ValueError) -> HTTPException:
    return HTTPException(400, str(exc))


def _resolve_root(tenant_id: str, user: dict, root: str | None) -> Path:
    """对话工作目录优先（本地绝对路径，白名单锚定），否则沙箱工作区根。

    root == "browse"：从默认本地根（白名单第一个，默认用户主目录）开始
    浏览——目录选择弹窗的起点，配合逐级 path 即可遍历白名单目录树。"""
    if root and root.strip():
        value = root.strip()
        if value == "browse":
            roots = workspace_fs.local_roots()
            if not roots:
                raise HTTPException(403, "本地目录能力已被管理员关闭（WORKSPACE_LOCAL_ROOTS 为空）")
            return Path(os.path.realpath(roots[0]))
        try:
            resolved = workspace_fs.resolve_local_workdir(value)
        except ValueError as exc:
            raise _bad_request(exc)
        if resolved is not None:
            return resolved
    return workspace_fs.workspace_root(tenant_id, str(user["id"]))


@router.get("/workspace/tree")
def tree(
    tenant_id: str,
    path: str = Query(default=""),
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, ctx.user, root)
    try:
        entries = workspace_fs.list_dir(base, path)
    except ValueError as exc:
        raise _bad_request(exc)
    return {"path": path, "absPath": str(base), "entries": entries}


@router.get("/workspace/git-status")
def git_status(
    tenant_id: str,
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, user, root)
    return workspace_git.git_status(base)


@router.get("/workspace/git-log")
def git_log(
    tenant_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    """提交历史（GitPanel「历史」区）：hash/短hash/作者/时间/说明。"""
    load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, user, root)
    return workspace_git.log(base, limit)


@router.get("/workspace/git-commit")
def git_commit_detail(
    tenant_id: str,
    sha: str = Query(...),
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    """单个提交的变更文件列表（历史条目点击展开）。"""
    load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, user, root)
    try:
        return workspace_git.show_commit(base, sha)
    except ValueError as exc:
        raise _bad_request(exc)


@router.get("/workspace/git-diff")
def git_diff(
    tenant_id: str,
    sha: str = Query(...),
    path: str = Query(...),
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    """单个提交中某文件的 unified diff（点击变更文件查看差异）。"""
    load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, user, root)
    try:
        return workspace_git.commit_diff(base, sha, path)
    except ValueError as exc:
        raise _bad_request(exc)


@router.get("/workspace/git-worktree-diff")
def git_worktree_diff(
    tenant_id: str,
    path: str = Query(...),
    staged: bool = Query(default=False),
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    """工作区未提交改动的 unified diff（GitPanel 变更列表点击文件查看改动）。"""
    load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, user, root)
    try:
        return workspace_git.worktree_diff(base, path, staged)
    except ValueError as exc:
        raise _bad_request(exc)


@router.get("/workspace/git-range-diff")
def git_range_diff(
    tenant_id: str,
    sha_a: str = Query(..., alias="shaA"),
    sha_b: str = Query(..., alias="shaB"),
    path: str | None = Query(default=None),
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    """任意两个提交之间的 unified diff（历史勾选 A/B 比较；path=文件级）。"""
    load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, user, root)
    try:
        return workspace_git.range_diff(base, sha_a, sha_b, path)
    except ValueError as exc:
        raise _bad_request(exc)


@router.get("/workspace/git-file-log")
def git_file_log(
    tenant_id: str,
    path: str = Query(...),
    limit: int = Query(default=50, ge=1, le=200),
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    """单个文件的提交历史（--follow 跟踪改名）。"""
    load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, user, root)
    try:
        return workspace_git.file_log(base, path, limit)
    except ValueError as exc:
        raise _bad_request(exc)


@router.get("/workspace/git-branches")
def git_branches(
    tenant_id: str,
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    """本地分支列表 + 当前分支。"""
    load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, user, root)
    return workspace_git.branches(base)


@router.post("/workspace/git-branch-create")
def git_branch_create(
    tenant_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """新建分支（默认从 HEAD）。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    try:
        workspace_git.branch_create(base, body.get("name") or "", (body.get("fromRef") or "").strip() or None)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.git_branch_created", {"name": body.get("name")})
    return {"ok": True, **workspace_git.branches(base)}


@router.post("/workspace/git-branch-checkout")
def git_branch_checkout(
    tenant_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """切换分支（未提交变更冲突时 git 拒绝并透传原因）。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    try:
        workspace_git.branch_checkout(base, body.get("name") or "")
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.git_branch_checkout", {"name": body.get("name")})
    return {"ok": True, **workspace_git.branches(base), **workspace_git.git_status(base)}


@router.post("/workspace/git-branch-delete")
def git_branch_delete(
    tenant_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """删除本地分支（force=true 用 -D 强删未合并分支）。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    try:
        workspace_git.branch_delete(base, body.get("name") or "", bool(body.get("force")))
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.git_branch_deleted", {"name": body.get("name"), "force": bool(body.get("force"))})
    return {"ok": True, **workspace_git.branches(base)}


@router.post("/workspace/git-reset")
def git_reset(
    tenant_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """提交记录回退到指定提交（soft=变更留暂存区 / mixed=留工作区 / hard=丢弃，需二次确认）。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    mode = (body.get("mode") or "soft").strip()
    try:
        workspace_git.reset_to(base, body.get("sha") or "", mode)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.git_reset", {"sha": body.get("sha"), "mode": mode})
    return {"ok": True, **workspace_git.git_status(base)}


@router.post("/workspace/git-discard")
def git_discard(
    tenant_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """丢弃工作区变更（已暂存内容不动；未跟踪文件被删除，需确认）。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    paths = [p for p in (body.get("paths") or []) if isinstance(p, str) and p.strip()]
    try:
        workspace_git.discard_changes(base, paths)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.git_discarded", {"count": len(paths)})
    return {"ok": True, **workspace_git.git_status(base)}


@router.post("/workspace/git-init")
def init_repo(
    tenant_id: str,
    body: dict = Body(default={}),
    user: dict = Depends(get_current_user),
):
    """在当前工作目录（root，本机目录或沙箱根）初始化 git 仓库。

    已是仓库返回 already=true；新建成功返回 initialized=true 并回分支名。"""
    ctx = load_tenant_context(user, tenant_id)
    root = (body.get("root") or "").strip()
    base = _resolve_root(tenant_id, ctx.user, root or None)
    try:
        initialized = workspace_fs.git_init(base)
    except ValueError as exc:
        raise _bad_request(exc)
    status = workspace_git.git_status(base)
    log_activity(ctx, "workspace.git_initialized" if initialized else "workspace.git_init_skipped", {"root": str(base)})
    return {"initialized": initialized, "already": not initialized, "branch": status.get("branch")}


@router.post("/workspace/git-stage")
def git_stage(
    tenant_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """暂存文件（paths 为空 = 全部变更 git add -A）。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    paths = [p for p in (body.get("paths") or []) if isinstance(p, str) and p.strip()]
    try:
        workspace_git.stage(base, paths)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.git_staged", {"count": len(paths) or "all"})
    return {"ok": True, **workspace_git.git_status(base)}


@router.post("/workspace/git-unstage")
def git_unstage(
    tenant_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """取消暂存（git reset HEAD --，工作区内容不变）。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    paths = [p for p in (body.get("paths") or []) if isinstance(p, str) and p.strip()]
    try:
        workspace_git.unstage(base, paths)
    except ValueError as exc:
        raise _bad_request(exc)
    return {"ok": True, **workspace_git.git_status(base)}


@router.post("/workspace/git-commit")
def git_commit(
    tenant_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """提交暂存区（message 必填）。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    message = (body.get("message") or "").strip()
    try:
        summary = workspace_git.commit(base, message)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.git_committed", {"summary": summary[:100]})
    return {"ok": True, "summary": summary, **workspace_git.git_status(base)}


@router.post("/workspace/git-push")
def git_push(
    tenant_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """推送当前分支到 origin（首次 -u 建立跟踪）。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    try:
        output = workspace_git.push(base)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.git_pushed", {"output": output[:160]})
    return {"ok": True, "output": output, **workspace_git.git_status(base)}


@router.get("/workspace/file")
def read_file(
    tenant_id: str,
    path: str = Query(...),
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, user, root)
    try:
        data = workspace_fs.read_file(base, path)
    except ValueError as exc:
        raise _bad_request(exc)
    return {"path": path, **data}


@router.put("/workspace/file")
def write_file(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    path = (body.get("path") or "").strip()
    content = body.get("content")
    root = (body.get("root") or "").strip() or None
    if not path or not isinstance(content, str):
        raise HTTPException(400, "path 与 content 为必填")
    load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, user, root)
    try:
        result = workspace_fs.write_file_atomic(base, path, content)
    except ValueError as exc:
        raise _bad_request(exc)
    return {"path": path, **result}


@router.post("/workspace/entries")
def create_entry(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    parent = (body.get("parentPath") or "").strip()
    name = (body.get("name") or "").strip()
    kind = body.get("type")
    root = (body.get("root") or "").strip() or None
    if not name or kind not in ("file", "dir"):
        raise HTTPException(400, "name 必填且 type 取 file/dir")
    load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, user, root)
    try:
        workspace_fs.create_entry(base, parent, name, kind == "dir")
    except ValueError as exc:
        raise _bad_request(exc)
    return {"ok": True}


@router.post("/workspace/entries/rename")
def rename_entry(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    path = (body.get("path") or "").strip()
    new_name = (body.get("newName") or "").strip()
    root = (body.get("root") or "").strip() or None
    if not path or not new_name:
        raise HTTPException(400, "path 与 newName 为必填")
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, ctx.user, root)
    try:
        workspace_fs.rename_entry(base, path, new_name)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.entry_renamed", {"path": path, "newName": new_name})
    return {"ok": True}


@router.post("/workspace/entries/move")
def move_entry(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    """移动条目到目标目录（文件树拖拽）；保持原名。"""
    path = (body.get("path") or "").strip()
    dest_dir = (body.get("destDir") or "").strip()
    root = (body.get("root") or "").strip() or None
    if not path:
        raise HTTPException(400, "path 为必填")
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, ctx.user, root)
    try:
        workspace_fs.move_entry(base, path, dest_dir)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.entry_moved", {"path": path, "destDir": dest_dir or "(根)"})
    return {"ok": True}


@router.post("/workspace/publish")
def publish(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    path = (body.get("path") or "").strip()
    name = (body.get("name") or "").strip() or None
    requirement_id = (body.get("requirementId") or "").strip() or None
    root = (body.get("root") or "").strip() or None
    if not path:
        raise HTTPException(400, "path 为必填")
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, ctx.user, root)
    try:
        artifact = workspace_publish.publish_path(ctx, base, path, name, requirement_id)
    except ValueError as exc:
        raise _bad_request(exc)
    except storage.StorageError as e:
        raise HTTPException(502, f"对象存储不可用：{e}") from e
    except RuntimeError as e:
        raise HTTPException(500, str(e)) from e
    log_activity(ctx, "workspace.published", {
        "artifactId": artifact["id"], "path": path, "name": artifact["name"], "size": artifact["sizeBytes"],
    })
    return artifact


@router.delete("/workspace/entries")
def delete_entry(
    tenant_id: str,
    path: str = Query(...),
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    if not path.strip():
        raise HTTPException(400, "工作区根不可删除")
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, ctx.user, root)
    try:
        workspace_fs.delete_entry(base, path)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.entry_deleted", {"path": path})
    return {"ok": True}


# --- dev server（本地工作台「运行」预览真实前端项目）------------------------


def _resolve_local_root(tenant_id: str, user: dict, root: str | None) -> Path:
    """dev server 只面向本机目录：root 必填且必须锚定白名单。

    沙箱工作区（平台 data/ 下）没有用户真实的 node_modules，跑不起来。"""
    value = (root or "").strip()
    if not value or value == "browse":
        raise HTTPException(400, "运行 dev server 需要先选择本机工作目录")
    try:
        resolved = workspace_fs.resolve_local_workdir(value)
    except ValueError as exc:
        raise _bad_request(exc)
    if resolved is None:
        raise HTTPException(400, "运行 dev server 需要先选择本机工作目录")
    return resolved


@router.post("/workspace/dev/start")
def dev_start(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    """启动工作目录的前端 dev server（幂等），预览区用返回端口直连预览。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_local_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    command = (body.get("command") or "").strip() or "npm run dev"
    try:
        result = workspace_dev.start(base, command)
    except ValueError as exc:
        raise _bad_request(exc)
    if result["status"] == "stopped" and result.get("returnCode") is not None:
        # 进程秒退：把日志尾部带回去辅助诊断（依赖缺失/脚本不存在等）。
        raise HTTPException(400, f"dev server 启动失败（exit {result['returnCode']}）：\n{result.get('logTail') or '（无输出）'}")
    log_activity(ctx, "workspace.dev_started", {"workdir": str(base), "command": command, "port": result.get("port")})
    return result


@router.get("/workspace/dev/status")
def dev_status(
    tenant_id: str,
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id)
    base = _resolve_local_root(tenant_id, user, root)
    return workspace_dev.status(base)


@router.post("/workspace/dev/stop")
def dev_stop(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_local_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    result = workspace_dev.stop(base)
    log_activity(ctx, "workspace.dev_stopped", {"workdir": str(base)})
    return result


@router.get("/workspace/dev/logs")
def dev_logs(
    tenant_id: str,
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id)
    base = _resolve_local_root(tenant_id, user, root)
    return workspace_dev.logs(base)

"""研发工作台——本地工作区（文件树 / 读写 / 条目操作 / git 状态）。

「本地」= 本机目录：对话级工作目录（root 查询参数，本机绝对路径）经
WORKSPACE_LOCAL_ROOTS 白名单锚定（默认用户主目录）；未指定 root 时回落
平台沙箱工作区（每租户每用户一个根，惰性初始化）。所有路径经
workspace_fs 消毒锚定，ValueError 统一转 400。

权限模型：本地工作台是登录成员的本地能力（与 Agent 对话同级），路由仅要求
登录 + 有效租户成员（load_tenant_context 无权限点）；写/发布等敏感动作
照常写 activity_events 审计。
"""
import asyncio
import mimetypes
import threading
import os
from pathlib import Path
from urllib.parse import quote as _urlquote

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse

import serializers
import storage
import workspace_dev
import workspace_docs
import workspace_fs
import workspace_game
import workspace_git
import workspace_mobile
import workspace_project
import workspace_publish
import workspace_ssh
import workspace_terminal
from db import execute, execute_returning, fetch_all, fetch_one
from deps import get_current_user, load_tenant_context, log_activity
from security import decrypt_secret, encrypt_secret

router = APIRouter(prefix="/api/tenants/{tenant_id}", tags=["workspace"])


def _q(value: str | None) -> str:
    """URL 查询参数转义（frame URL 拼接用）。"""
    return _urlquote(value or "", safe="")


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


@router.post("/workspace/git-pull")
def git_pull(
    tenant_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """拉取远端并快进合并到当前分支（分叉/冲突时拒绝并透传原因）。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    try:
        result = workspace_git.pull(base)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.git_pulled", {
        "fastForward": result["fastForward"],
        "changed": result["changed"][:20],
    })
    return {"ok": True, **result, **workspace_git.git_status(base)}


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


# --- 移动预览（Studio Android/iOS 形态：项目识别 / 设备发现 / 预览进程） ------
#
# 与 dev server 并列的移动链路：Flutter 项目 flutter run（设备镜像或 Web 壳）。
# 端点语义与 dev/* 对齐（start 幂等 / status 轮询 / stop 可停 / logs 诊断）。


@router.get("/workspace/project-type")
def project_type(
    tenant_id: str,
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    """工作目录的技术栈识别（Studio 形态自动切换的依据，纯磁盘证据）。"""
    load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, user, root)
    return workspace_project.detect_project_type(base)


@router.get("/workspace/devices")
def devices(
    tenant_id: str,
    user: dict = Depends(get_current_user),
):
    """宿主机在线移动设备（flutter devices + adb devices 合并去重）。

    工具链缺席 → 200 + 空列表 + toolchains 布尔（前端展示引导安装）。"""
    load_tenant_context(user, tenant_id)
    return workspace_project.list_devices()


@router.post("/workspace/mobile/start")
def mobile_start(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    """启动移动预览（flutter run：mirror = 设备镜像 / web = Web 壳）。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_local_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    mode = (body.get("mode") or "mirror").strip()
    device_id = (body.get("deviceId") or "").strip() or None
    try:
        result = workspace_mobile.start(base, mode, device_id)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.mobile_preview_started", {
        "workdir": str(base), "mode": mode, "deviceId": device_id,
        "status": result.get("status"),
    })
    return result


@router.get("/workspace/mobile/status")
def mobile_status(
    tenant_id: str,
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id)
    base = _resolve_local_root(tenant_id, user, root)
    return workspace_mobile.status(base)


@router.post("/workspace/mobile/stop")
def mobile_stop(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_local_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    result = workspace_mobile.stop(base)
    log_activity(ctx, "workspace.mobile_preview_stopped", {"workdir": str(base)})
    return result


@router.get("/workspace/mobile/logs")
def mobile_logs(
    tenant_id: str,
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id)
    base = _resolve_local_root(tenant_id, user, root)
    return workspace_mobile.logs(base)


@router.get("/workspace/mobile/frame")
def mobile_frame(
    tenant_id: str,
    root: str | None = Query(default=None, alias="root"),
    t: float = Query(default=0),
    user: dict = Depends(get_current_user),
):
    """最新一帧（PNG）——前端 <img> 拉取（frame-wait 长轮询返回的 URL）。

    t 仅作缓存破坏参数。带 Authorization 的 fetch 拉帧后转 blob URL 渲染。"""
    load_tenant_context(user, tenant_id)
    base = _resolve_local_root(tenant_id, user, root)
    frame = workspace_mobile.latest_frame(base)
    if frame is None:
        raise HTTPException(404, "暂无可用帧（预览未启动或尚未出图）")
    return Response(content=frame, media_type="image/png")


@router.post("/workspace/mobile/tap")
def mobile_tap(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    """镜像预览交互：把相对坐标 (0..1) 点击到模拟器屏幕（v1 只支持 iOS 模拟器）。

    后端换算屏幕坐标并合成 CGEvent（需 Simulator 短暂前台），帧泵随后
    捕捉画面变化（1.5s 内）推给前端长轮询。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_local_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    try:
        x = float(body.get("x"))
        y = float(body.get("y"))
    except (TypeError, ValueError):
        raise _bad_request("点击坐标不合法（x/y 应为 0..1 相对坐标）")
    try:
        result = workspace_mobile.tap(base, x, y)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.mobile_preview_tapped", {
        "workdir": str(base), "x": x, "y": y,
    })
    return result


@router.get("/workspace/mobile/frame-wait")
async def mobile_frame_wait(
    tenant_id: str,
    root: str | None = Query(default=None, alias="root"),
    wait: float = Query(default=8.0, ge=0.0, le=15.0),
    user: dict = Depends(get_current_user),
):
    """等待下一帧（长轮询帧泵出口）：有帧或超时返回。

    返回 {"frameUrl": ...}（前端带认证 fetch 该 URL）或 {"timeout": true}。"""
    import time as _time

    load_tenant_context(user, tenant_id)
    base = _resolve_local_root(tenant_id, user, root)
    deadline = _time.time() + wait
    while _time.time() < deadline:
        if workspace_mobile.status(base).get("status") == "stopped":
            return {"stopped": True}
        frame = workspace_mobile.latest_frame(base)
        if frame is not None:
            return {"frameUrl": f"/api/tenants/{tenant_id}/workspace/mobile/frame?root={_q(root)}&t={_time.time()}"}
        await asyncio.sleep(0.5)
    return {"timeout": True}


# --- 视频流镜像（L1+：H264 透传，前端 WebCodecs 解码） ----------------------


@router.post("/workspace/mobile/stream/start")
def mobile_stream_start(
    tenant_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """启动 Android 设备的 H264 实时镜像流（screenrecord 循环透传）。

    返回 {ok, codec, reused}；iOS 设备不支持（simctl 无实时流出口）报 400。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_local_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    device_id = (body.get("deviceId") or "").strip()
    if not device_id:
        raise _bad_request("缺少 deviceId——视频流镜像需要指定 Android 设备")
    try:
        result = workspace_mobile.stream_start(base, device_id)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.mobile_stream_started", {
        "workdir": str(base), "deviceId": device_id,
    })
    return result


@router.get("/workspace/mobile/stream")
async def mobile_stream(
    tenant_id: str,
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    """H264 流订阅（SSE）：data 块为 base64 编码的流分块。

    首批 data 为历史缓冲回放（SPS/PPS/IDR——解码器配置 + 首画面），
    之后逐块实时推送；30s 无数据发 comment 心跳行保活。"""
    import base64

    load_tenant_context(user, tenant_id)
    base = _resolve_local_root(tenant_id, user, root)
    try:
        gen = workspace_mobile.stream_subscribe(base)
    except ValueError as exc:
        raise _bad_request(exc)

    async def _event_stream():
        loop = asyncio.get_event_loop()
        # 生成器是同步阻塞的（queue.get timeout 30s）：放线程池拉，避免卡事件循环
        import functools

        def _next_chunk(it):
            try:
                return next(it), False
            except StopIteration:
                return None, True

        it = iter(gen)
        try:
            while True:
                chunk, done = await loop.run_in_executor(None, functools.partial(_next_chunk, it))
                if done:
                    break
                if not chunk:
                    yield b": keep-alive\n\n"  # 心跳 comment 行
                    continue
                payload = base64.b64encode(chunk).decode("ascii")
                yield f"data: {payload}\n\n".encode("ascii")
        finally:
            await loop.run_in_executor(None, lambda: it.close() if hasattr(it, "close") else None)

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/workspace/mobile/stream/status")
def mobile_stream_status(
    tenant_id: str,
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    """流会话状态（active / 订阅数 / 历史缓冲大小）。"""
    load_tenant_context(user, tenant_id)
    base = _resolve_local_root(tenant_id, user, root)
    return workspace_mobile.stream_status(base)


@router.post("/workspace/mobile/stream/stop")
def mobile_stream_stop(
    tenant_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """停止视频流会话（幂等）。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_local_root(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    workspace_mobile.stream_stop(base)
    log_activity(ctx, "workspace.mobile_stream_stopped", {"workdir": str(base)})
    return {"ok": True}


# --- 游戏预览（game 工作台：静态游戏服务，参考 ohmygame preview 模式）-------
#
# HTML5 游戏（零依赖单页 / Phaser / Three.js / Godot Web 导出）不需要 npm
# dev server：游戏目录本身就是静态站点。workspace_game 每目录起一个绑
# 127.0.0.1 的只读静态服务（入口发现 dist/ > build/web/ > 根 index.html），
# 前端 iframe 直连。端点语义与 dev/* 对齐（start 幂等 / status 轮询 /
# stop 可停 / logs 诊断），另加 changes（变更监视——静态服务无 HMR，
# 前端轮询 changedAt 提示「游戏文件已变更，刷新预览」）。
#
# 目录解析与终端同策略（_terminal_cwd）：本机白名单目录优先，root 缺省
# 回落沙箱工作区根——沙箱里的原型/游戏产物同样可预览（smoke 走这条）。


def _game_cwd(tenant_id: str, user: dict, root: str | None) -> Path:
    value = (root or "").strip()
    if value and value != "browse":
        try:
            resolved = workspace_fs.resolve_local_workdir(value)
        except ValueError as exc:
            raise _bad_request(exc)
        if resolved is not None:
            return resolved
    return workspace_fs.workspace_root(tenant_id, str(user["id"]))


@router.post("/workspace/game/start")
def game_start(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    """启动工作目录的游戏静态预览服务（幂等），预览区用返回端口直连。

    entry 为服务子目录（相对 root，可空 = 自动发现 index.html）。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _game_cwd(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    entry = (body.get("entry") or "").strip() or None
    try:
        result = workspace_game.start(base, entry)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.game_started", {"workdir": str(base), "entryDir": result.get("entryDir"), "port": result.get("port")})
    return result


@router.get("/workspace/game/status")
def game_status(
    tenant_id: str,
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id)
    base = _game_cwd(tenant_id, user, root)
    return workspace_game.status(base)


@router.get("/workspace/game/changes")
def game_changes(
    tenant_id: str,
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    """入口目录变更监视（mtime 扫描）：changed=true 提示前端刷新预览。"""
    load_tenant_context(user, tenant_id)
    base = _game_cwd(tenant_id, user, root)
    return workspace_game.changes(base)


@router.post("/workspace/game/stop")
def game_stop(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id)
    base = _game_cwd(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    result = workspace_game.stop(base)
    log_activity(ctx, "workspace.game_stopped", {"workdir": str(base)})
    return result


@router.get("/workspace/game/logs")
def game_logs(
    tenant_id: str,
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id)
    base = _game_cwd(tenant_id, user, root)
    return workspace_game.logs(base)


@router.get("/workspace/game/asset")
def game_asset(
    tenant_id: str,
    path: str = Query(...),
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    """游戏资源原始字节（图片/音频内嵌预览用——/workspace/file 是 UTF-8
    文本语义，二进制资产会损坏）。路径消毒同 read_file；MIME 按扩展名
    推断，未知类型 octet-stream。"""
    load_tenant_context(user, tenant_id)
    base = _game_cwd(tenant_id, user, root)
    try:
        target = workspace_fs.resolve_in_root(base, path)
    except ValueError as exc:
        raise _bad_request(exc)
    if not target.is_file():
        raise HTTPException(404, "资源不存在")
    mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return Response(content=target.read_bytes(), media_type=mime)


# --- 业务工作台（business）——通用二进制文件读写 ---------------------------
#
# /workspace/file 是 UTF-8 文本语义（decode replace），Office/PDF/图片等
# 二进制格式必须走原始字节端点。读带 Range 支持（PDF.js 分页拉取），写走
# multipart 上传（浏览器无法 JSON 直传二进制），均经 workspace_fs 消毒。

RAW_READ_MAX_BYTES = 512 * 1024 * 1024  # 单次读上限 512 MiB（防内存爆）
RAW_WRITE_MAX_BYTES = 512 * 1024 * 1024  # 单次写上限 512 MiB


@router.get("/workspace/raw")
def read_raw_file(
    tenant_id: str,
    path: str = Query(...),
    root: str | None = Query(default=None, alias="root"),
    download: bool = Query(default=False),
    request: Request = None,
    user: dict = Depends(get_current_user),
):
    """任意文件原始字节（业务工作台预览/下载）。Range 请求回 206 分段
    （PDF.js 按需拉页），无 Range 回全量；download=1 时附下载头。"""
    load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, user, root)
    try:
        target = workspace_fs.resolve_in_root(base, path)
    except ValueError as exc:
        raise _bad_request(exc)
    if not target.is_file():
        raise HTTPException(404, "文件不存在")
    size = target.stat().st_size
    mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    headers = {"Accept-Ranges": "bytes", "X-File-Size": str(size)}
    if download:
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{_q(target.name)}"

    range_value = request.headers.get("range") if request is not None else None
    if range_value:
        # 单段 Range（bytes=start-end）：PDF.js/视频拖动都只用单段，多段不支持。
        try:
            unit, _, spec = range_value.partition("=")
            if unit.strip().lower() != "bytes":
                raise ValueError
            start_s, _, end_s = spec.strip().partition("-")
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else size - 1
            if start < 0 or end < start or start >= size:
                raise ValueError
            end = min(end, size - 1)
        except ValueError:
            raise HTTPException(416, "Range 不合法")
        length = end - start + 1
        if length > RAW_READ_MAX_BYTES:
            raise HTTPException(413, "Range 超过单次读上限")
        with target.open("rb") as f:
            f.seek(start)
            data = f.read(length)
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        return Response(content=data, media_type=mime, status_code=206, headers=headers)

    if size > RAW_READ_MAX_BYTES:
        raise HTTPException(413, f"文件超过单次读上限 {RAW_READ_MAX_BYTES // (1024 * 1024)} MiB")
    return Response(content=target.read_bytes(), media_type=mime, headers=headers)


@router.post("/workspace/raw")
def write_raw_file(
    tenant_id: str,
    path: str = Form(...),
    file: UploadFile = File(...),
    root: str | None = Form(default=None),
    user: dict = Depends(get_current_user),
):
    """二进制文件写入（multipart 上传；图片编辑回写/Office 保存/上传新文件）。
    原子写：temp sibling + os.replace，失败时目标保持原样。"""
    ctx = load_tenant_context(user, tenant_id)
    base = _resolve_root(tenant_id, user, root)
    payload = file.file.read()
    if len(payload) > RAW_WRITE_MAX_BYTES:
        raise HTTPException(413, f"文件超过写入上限 {RAW_WRITE_MAX_BYTES // (1024 * 1024)} MiB")
    try:
        size = workspace_fs.write_bytes_atomic(base, path, payload)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.raw_written", {"path": path, "size": size})
    return {"path": path, "size": size}


# --- 业务工作台文档（Word/Excel/PPT 结构化读写 + PDF 页渲染） ----------------

def _doc_target(tenant_id: str, user: dict, path: str, root: str | None) -> tuple[Path, Path]:
    """解析 (工作区根, 目标文件)；路径越界 / 文件不存在统一转 4xx。"""
    base = _resolve_root(tenant_id, user, root)
    try:
        target = workspace_fs.resolve_in_root(base, path)
    except ValueError as exc:
        raise _bad_request(exc)
    if not target.is_file():
        raise HTTPException(404, "文件不存在")
    return base, target


_doc_write_lock = threading.Lock()


def _doc_version(target: Path) -> str:
    st = target.stat()
    return f'{st.st_ino}:{st.st_mtime_ns}:{st.st_size}'


@router.get("/workspace/doc/read")
def read_doc(
    tenant_id: str,
    path: str = Query(...),
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    """Word/Excel/PPT 结构化内容 / PDF 元信息（业务工作台在线查看）。"""
    load_tenant_context(user, tenant_id)
    _, target = _doc_target(tenant_id, user, path, root)
    try:
        return {'version': _doc_version(target), **workspace_docs.read_document(target)}
    except ValueError as exc:
        raise _bad_request(exc)


@router.post("/workspace/doc/save")
def save_doc(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    """把结构化编辑结果写回原文档（保留既有样式/格式，原子写）。"""
    path = body.get('path')
    payload = body.get("payload")
    root = (body.get("root") or "").strip() or None
    if not isinstance(path, str) or not path or not isinstance(payload, dict):
        raise HTTPException(400, "path 与 payload 为必填")
    ctx = load_tenant_context(user, tenant_id)
    base, target = _doc_target(tenant_id, ctx.user, path, root)
    try:
        version = payload.get('version')
        if version != _doc_version(target):
            raise HTTPException(409, '磁盘文件已变化，请复制修改内容后重新打开')
        data = workspace_docs.save_document(target, payload)
        with _doc_write_lock:
            if version != _doc_version(target):
                raise HTTPException(409, '保存时文件已变化，未覆盖磁盘内容')
            size = workspace_fs.write_bytes_atomic(base, path, data)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.doc_saved", {"path": path, "size": size})
    return {"ok": True, "path": path, "size": size}


@router.get("/workspace/doc/pdf-page")
def pdf_page(
    tenant_id: str,
    path: str = Query(...),
    page: int = Query(default=1),
    width: int = Query(default=1200),
    root: str | None = Query(default=None, alias="root"),
    user: dict = Depends(get_current_user),
):
    """PDF 单页渲染 PNG（1 基页码；按需拉页，不整本载入前端）。"""
    load_tenant_context(user, tenant_id)
    _, target = _doc_target(tenant_id, user, path, root)
    try:
        data = workspace_docs.render_pdf_page(target, page, width)
    except ValueError as exc:
        raise _bad_request(exc)
    return Response(content=data, media_type="image/png", headers={"Cache-Control": "no-store"})


# --- 终端（本地工作台「终端」页签——PTY 会话 + 帧式长轮询） --------------------
#
# 模型参考 dsh-better-sidebar 的宿主终端服务：进程生命周期归后端，前端视图
# 可拆卸重接（同 id 再拉帧即接回活 shell）；没有 WebSocket 就用长轮询——
# 帧（snapshot/output/exit）语义与 WS 版本一致。


def _terminal_cwd(tenant_id: str, user: dict, root: str | None) -> Path:
    """终端工作目录：有本地白名单目录用之，否则沙箱工作区根。"""
    value = (root or "").strip()
    if value and value != "browse":
        try:
            resolved = workspace_fs.resolve_local_workdir(value)
        except ValueError as exc:
            raise _bad_request(exc)
        if resolved is not None:
            return resolved
    return workspace_fs.workspace_root(tenant_id, str(user["id"]))


def _own_terminal(session: "workspace_terminal.TerminalSession | None", tenant_id: str, user: dict) -> bool:
    """会话存在且属于 (tenant, user)——会话 id 前缀即归属，双重校验不越权。"""
    return session is not None and session.id.startswith(f"{tenant_id}:{user['id']}")


@router.get("/workspace/terminals")
def list_terminals(
    tenant_id: str,
    user: dict = Depends(get_current_user),
):
    """当前用户的会话列表（终端 tab 栏恢复用——重开页面能看到活 shell）。"""
    load_tenant_context(user, tenant_id)
    items = [s.info() for s in workspace_terminal.sessions_of(tenant_id, str(user["id"]))]
    return {"items": items, "maxSessions": workspace_terminal.max_sessions()}


@router.post("/workspace/terminals")
async def open_terminal(
    tenant_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """新开终端会话（起 PTY），返回首屏快照帧 + 会话信息。

    async 是必须的：TerminalSession 的 add_reader 读监听要挂到运行中的
    事件循环（同步路由跑在线程池里没有 loop，add_reader 会失败）。"""
    ctx = load_tenant_context(user, tenant_id)
    cwd = _terminal_cwd(tenant_id, ctx.user, (body.get("root") or "").strip() or None)
    try:
        cols = max(2, min(int(body.get("cols") or 120), 500))
        rows = max(1, min(int(body.get("rows") or 30), 200))
    except (TypeError, ValueError):
        raise HTTPException(400, "cols/rows 必须是整数")
    try:
        session = workspace_terminal.open_session(tenant_id, str(ctx.user["id"]), cwd, cols, rows)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.terminal_opened", {"cwd": str(cwd), "sessionId": session.id})
    return {"sessionId": session.id, "snapshot": session.snapshot(), "info": session.info()}


@router.get("/workspace/terminals/{sid}/frames")
async def poll_frames(
    tenant_id: str,
    sid: str,
    wait: float = Query(default=15, ge=0, le=30),
    attach: bool = Query(default=False),
    user: dict = Depends(get_current_user),
):
    """长轮询取帧：attach=1 前置快照帧（重接/重开标签），否则只给增量。

    attach 且会话已有 pending 帧时不等满 wait——快照 + 存量一次带走，
    视图重挂载（切 tab 回来）能立刻整屏回放，不用干等一个轮询周期。"""
    load_tenant_context(user, tenant_id)
    session = workspace_terminal.get(sid)
    if not _own_terminal(session, tenant_id, user):
        # 会话不存在/不属于本人：用 exit 帧告诉前端「终端已不在」。对应
        # sidebar 的 missingTerminal 语义（不 404——帧协议内表达更顺）。
        return {"frames": [{"type": "exit", "sequence": 0, "info": {"id": sid, "state": "exited", "exitCode": None}}], "info": None}
    frames: list[dict] = []
    if attach:
        frames.append(session.snapshot())
        # 快照已含 pending 帧的语料（同一环形缓冲），先落袋再继续等新帧。
        if session.pending_count() > 0:
            frames.extend(await session.frames(0))
            return {"frames": frames, "info": session.info()}
    frames.extend(await session.frames(wait))
    return {"frames": frames, "info": session.info()}


@router.post("/workspace/terminals/{sid}/input")
def terminal_input(
    tenant_id: str,
    sid: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """写入终端输入（键击/粘贴，UTF-8 文本，上限 128KB/次）。"""
    load_tenant_context(user, tenant_id)
    session = workspace_terminal.get(sid)
    if _own_terminal(session, tenant_id, user):
        data = body.get("data")
        if isinstance(data, str):
            session.write(data)
    return {"ok": True}


@router.post("/workspace/terminals/{sid}/resize")
def terminal_resize(
    tenant_id: str,
    sid: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """透传窗口尺寸（xterm fit 后调用，shell 重排提示符）。"""
    load_tenant_context(user, tenant_id)
    session = workspace_terminal.get(sid)
    if _own_terminal(session, tenant_id, user):
        try:
            cols = int(body.get("cols") or 0)
            rows = int(body.get("rows") or 0)
        except (TypeError, ValueError):
            return {"ok": False}
        if 2 <= cols <= 500 and 1 <= rows <= 200:
            session.resize(cols, rows)
    return {"ok": True}


@router.post("/workspace/terminals/{sid}/close")
async def terminal_close(
    tenant_id: str,
    sid: str,
    user: dict = Depends(get_current_user),
):
    """显式关闭（杀 shell）——对应 sidebar 的「关 tab 才结束进程」契约。"""
    ctx = load_tenant_context(user, tenant_id)
    session = workspace_terminal.get(sid)
    if not _own_terminal(session, tenant_id, user):
        return {"ok": False}
    closed = await workspace_terminal.close_session(sid)
    if closed:
        log_activity(ctx, "workspace.terminal_closed", {"sessionId": sid})
    return {"ok": closed}


# --- SSH 远程（本地工作台「SSH」页签——主机档案 + 远程交互终端） --------------
#
# 主机档案租户级共享（凭证加密入库、API 永不回明文）；终端会话与本地 PTY
# 同构：后端持有 paramiko channel，前端复用 TerminalView（帧式长轮询），
# 仅路由前缀不同（/workspace/ssh/…）。host key 首连 pin：新建/测试连接时
# 由 probe 探测并落指纹，之后连接只接受该指纹（变更即拒绝）。


def _own_ssh_session(session: "workspace_ssh.SshSession | None", tenant_id: str, user: dict) -> bool:
    """会话存在且属于 (tenant, user)——id 前缀即归属，双重校验不越权。"""
    return session is not None and session.id.startswith(f"{tenant_id}:{user['id']}")


def _ssh_host_or_404(tenant_id: str, host_id: str) -> dict:
    row = fetch_one("SELECT * FROM ssh_hosts WHERE id=%s AND tenant_id=%s", (host_id, tenant_id))
    if not row:
        raise HTTPException(404, "SSH 主机不存在")
    return row


def _ssh_spec_from_row(row: dict) -> workspace_ssh.SshHostSpec:
    """档案行 → 连接参数（服务端解密；仅拨号瞬间存在于内存）。"""
    return workspace_ssh.SshHostSpec(
        host_id=str(row["id"]),
        name=row["name"],
        hostname=row["hostname"],
        port=int(row.get("port") or 22),
        username=row["username"],
        password=decrypt_secret(row.get("password_enc")),
        private_key=decrypt_secret(row.get("private_key_enc")),
        passphrase=decrypt_secret(row.get("private_key_passphrase_enc")),
    )


def _ssh_credential_parts(body: dict) -> tuple[tuple[str | None, str | None, str | None], dict]:
    """请求体凭证字段 → ((password, privateKey, passphrase), 加密列)。

    凭证字段缺省 = 保留已存值；空串 = 清除；非空 = 替换（与集成配置页
    clientSecret 的语义一致）。columns 里的 None 表示「请求没带」，
    由调用方决定是落 NULL 还是回填库中旧值。"""
    password = body.get("password")
    private_key = body.get("privateKey")
    passphrase = body.get("privateKeyPassphrase")
    if password is not None and not str(password).strip():
        password = ""
    if private_key is not None and not str(private_key).strip():
        private_key = ""
    if passphrase is not None and not str(passphrase).strip():
        passphrase = ""
    columns = {
        "password_enc": encrypt_secret(password) if password else None,
        "private_key_enc": encrypt_secret(private_key) if private_key else None,
        "private_key_passphrase_enc": encrypt_secret(passphrase) if passphrase else None,
    }
    return (password or None, private_key or None, passphrase or None), columns


@router.get("/workspace/ssh/hosts")
def ssh_hosts_list(
    tenant_id: str,
    user: dict = Depends(get_current_user),
):
    """租户内 SSH 主机列表（凭证只回有无/掩码态）。"""
    load_tenant_context(user, tenant_id)
    rows = fetch_all("SELECT * FROM ssh_hosts WHERE tenant_id=%s ORDER BY created_at", (tenant_id,))
    return [serializers.ssh_host(r) for r in rows]


@router.post("/workspace/ssh/hosts")
async def ssh_host_create(
    tenant_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """新建 SSH 主机档案（实测连接 + host key 首连 pin）。

    probe=true（默认）：入库前先实测拨号+认证，失败直接 400（消息含
    原因），避免档案列表里堆满连不通的死主机；成功则把 host key 指纹
    pin 进档案（后续连接只接受该指纹）。probe=false 跳过（不推荐，
    档案无指纹时开终端会被拒）。"""
    ctx = load_tenant_context(user, tenant_id)
    name = (body.get("name") or "").strip()
    hostname = (body.get("hostname") or "").strip()
    username = (body.get("username") or "").strip()
    try:
        port = int(body.get("port") or 22)
    except (TypeError, ValueError):
        raise HTTPException(400, "端口必须是整数")
    try:
        workspace_ssh.validate_host_spec(hostname, port, username)
    except ValueError as exc:
        raise _bad_request(exc)
    if not name:
        raise HTTPException(400, "请输入主机名称")
    (password, private_key, passphrase), columns = _ssh_credential_parts(body)
    if not password and not private_key:
        raise HTTPException(400, "请至少提供密码或私钥其中一种凭证")

    spec = workspace_ssh.SshHostSpec(
        host_id="pending", name=name, hostname=hostname, port=port,
        username=username, password=password, private_key=private_key, passphrase=passphrase,
    )
    fingerprint: str | None = None
    key_type: str | None = None
    probe_ok = True
    probe_error: str | None = None
    if body.get("probe", True):
        try:
            result = await asyncio.get_running_loop().run_in_executor(None, workspace_ssh.probe_host, spec)
            fingerprint = result["fingerprint"]
            key_type = result["keyType"]
        except ValueError as exc:
            probe_ok = False
            probe_error = str(exc)
            if not body.get("trusted"):
                raise _bad_request(exc)

    row = execute_returning(
        """INSERT INTO ssh_hosts
             (tenant_id, name, hostname, port, username, password_enc,
              private_key_enc, private_key_passphrase_enc, host_key_fingerprint,
              last_probe_ok, last_probe_at, last_probe_error, created_by)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), %s, %s)
           RETURNING *""",
        (
            tenant_id, name, hostname, port, username,
            columns["password_enc"], columns["private_key_enc"],
            columns["private_key_passphrase_enc"], fingerprint,
            probe_ok, probe_error, str(user["id"]),
        ),
    )
    log_activity(ctx, "workspace.ssh_host_created", {"name": name, "hostname": hostname, "probeOk": probe_ok})
    if not probe_ok:
        raise _bad_request(ValueError(f"主机已保存但连接测试失败：{probe_error}"))
    host = serializers.ssh_host(row)
    host["probedKeyType"] = key_type
    return host


@router.put("/workspace/ssh/hosts/{host_id}")
async def ssh_host_update(
    tenant_id: str,
    host_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """更新主机档案（凭证字段缺省=保留，空串=清除；地址/端口/名称可改）。"""
    ctx = load_tenant_context(user, tenant_id)
    row = _ssh_host_or_404(tenant_id, host_id)

    name = (body.get("name") or "").strip() or row["name"]
    hostname = (body.get("hostname") or "").strip() or row["hostname"]
    username = (body.get("username") or "").strip() or row["username"]
    try:
        port = int(body.get("port") or row.get("port") or 22)
    except (TypeError, ValueError):
        raise HTTPException(400, "端口必须是整数")
    try:
        workspace_ssh.validate_host_spec(hostname, port, username)
    except ValueError as exc:
        raise _bad_request(exc)

    (password, private_key, passphrase), columns = _ssh_credential_parts(body)
    # 凭证语义：请求体没带该字段 = 沿用库里旧值；带空串 = 清除。
    if password is None and "password" not in body:
        columns["password_enc"] = row.get("password_enc")
    if private_key is None and "privateKey" not in body:
        columns["private_key_enc"] = row.get("private_key_enc")
    if passphrase is None and "privateKeyPassphrase" not in body:
        columns["private_key_passphrase_enc"] = row.get("private_key_passphrase_enc")
    if not decrypt_secret(columns["password_enc"]) and not decrypt_secret(columns["private_key_enc"]):
        raise HTTPException(400, "更新后主机将没有任何凭证：请保留或提供密码/私钥")

    updated = execute_returning(
        """UPDATE ssh_hosts
           SET name=%s, hostname=%s, port=%s, username=%s,
               password_enc=%s, private_key_enc=%s, private_key_passphrase_enc=%s
           WHERE id=%s AND tenant_id=%s
           RETURNING *""",
        (
            name, hostname, port, username,
            columns["password_enc"], columns["private_key_enc"],
            columns["private_key_passphrase_enc"], host_id, tenant_id,
        ),
    )
    log_activity(ctx, "workspace.ssh_host_updated", {"hostId": host_id, "name": name})
    return serializers.ssh_host(updated)


@router.delete("/workspace/ssh/hosts/{host_id}")
def ssh_host_delete(
    tenant_id: str,
    host_id: str,
    user: dict = Depends(get_current_user),
):
    """删除主机档案（不影响已建立的活会话——会话持解密后的参数）。"""
    from db import execute

    ctx = load_tenant_context(user, tenant_id)
    _ssh_host_or_404(tenant_id, host_id)
    execute("DELETE FROM ssh_hosts WHERE id=%s AND tenant_id=%s", (host_id, tenant_id))
    log_activity(ctx, "workspace.ssh_host_deleted", {"hostId": host_id})
    return {"ok": True}


@router.post("/workspace/ssh/hosts/{host_id}/probe")
async def ssh_host_probe(
    tenant_id: str,
    host_id: str,
    user: dict = Depends(get_current_user),
):
    """测试连接（实测拨号+认证）；结果写 last_probe_*，host key 未 pin 时顺带 pin。

    host key 已 pin 且本次指纹不同 → 400（疑似中间人，不更新档案）；
    远端合法换钥匙后由管理员删除主机重建。"""
    from db import execute

    ctx = load_tenant_context(user, tenant_id)
    row = _ssh_host_or_404(tenant_id, host_id)
    spec = _ssh_spec_from_row(row)
    pinned = row.get("host_key_fingerprint")
    try:
        result = await asyncio.get_running_loop().run_in_executor(None, workspace_ssh.probe_host, spec)
    except ValueError as exc:
        execute(
            "UPDATE ssh_hosts SET last_probe_ok=FALSE, last_probe_at=now(), last_probe_error=%s WHERE id=%s",
            (str(exc), host_id),
        )
        raise _bad_request(exc)
    if pinned and pinned != result["fingerprint"]:
        message = "远程主机 host key 与已信任指纹不一致（疑似中间人或主机已更换），连接测试被拒绝"
        execute(
            "UPDATE ssh_hosts SET last_probe_ok=FALSE, last_probe_at=now(), last_probe_error=%s WHERE id=%s",
            (message, host_id),
        )
        raise _bad_request(ValueError(message))
    execute(
        "UPDATE ssh_hosts SET last_probe_ok=TRUE, last_probe_at=now(), last_probe_error=NULL, host_key_fingerprint=%s WHERE id=%s",
        (result["fingerprint"], host_id),
    )
    log_activity(ctx, "workspace.ssh_host_probed", {"hostId": host_id, "ok": True})
    return {"ok": True, "fingerprint": result["fingerprint"], "keyType": result["keyType"], "banner": result.get("banner")}


@router.get("/workspace/ssh/sessions")
def ssh_sessions_list(
    tenant_id: str,
    user: dict = Depends(get_current_user),
):
    """当前用户的 SSH 会话列表（tab 栏恢复用——重开页面能接回活连接）。

    items 的 hostId 来源可能是 ssh_hosts 档案（自建主机）或 environments
    环境（env- 前缀），前端按 kind=ssh 一视同仁。"""
    load_tenant_context(user, tenant_id)
    items = [s.info() for s in workspace_ssh.sessions_of(tenant_id, str(user["id"]))]
    return {"items": items, "maxSessions": workspace_terminal.max_sessions()}


def _env_ssh_spec_from_row(row: dict) -> workspace_ssh.SshHostSpec:
    """环境行 → SSH 连接参数（hostname=ip，端口取 config.sshPort 或 22）。

    环境配置面向部署/监控，SSH 只是复用其 ip/username/password；端口与
    host key 指纹放在 config jsonb（不新增列，不动 environments 表结构）。"""
    config = row.get("config") or {}
    try:
        port = int(config.get("sshPort") or 22)
    except (TypeError, ValueError):
        port = 22
    return workspace_ssh.SshHostSpec(
        host_id=f"env-{row['id']}",
        name=row["name"],
        hostname=(row.get("ip") or "").strip(),
        port=port,
        username=(row.get("username") or "").strip(),
        password=decrypt_secret(row.get("password_enc")),
    )


def _pin_env_fingerprint(tenant_id: str, env_id: str, fingerprint: str) -> None:
    """把 host key 指纹写进 environments.config.sshFingerprint（幂等）。

    jsonb_build_object 全参数化——指纹是 hex 串，直接拼进 jsonb 字面量
    会被当 numeric 解析（'2a45...' 以数字开头时炸语法），永远不要拼。"""
    from db import execute as _execute

    _execute(
        """UPDATE environments
           SET config = coalesce(config, '{}'::jsonb) || jsonb_build_object('sshFingerprint', %s)
           WHERE id=%s AND tenant_id=%s""",
        (fingerprint, env_id, tenant_id),
    )


@router.post("/workspace/ssh/sessions")
async def ssh_session_open(
    tenant_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    """连接主机开交互 shell（paramiko channel），返回首屏快照 + 会话信息。

    hostId 两种来源：
    - ssh_hosts 档案 id（自建主机：凭证与指纹都在档案里，未 pin 先去
      主机列表「测试连接」）；
    - env-<environments.id>（环境配置直连：hostname=ip、username/password
      用环境字段，host key 首连自动 pin 到 config.sshFingerprint——环境是
      管理员维护的受信资产，TOFU 语义一致；指纹已存则强制比对）。

    拨号在线程池跑（CONNECT_TIMEOUT 内失败即 400，不挂死路由）。"""
    ctx = load_tenant_context(user, tenant_id)
    host_id = (body.get("hostId") or "").strip()
    if not host_id:
        raise HTTPException(400, "hostId 为必填")
    fingerprint: str | None = None
    if host_id.startswith("env-"):
        env_id = host_id[len("env-"):]
        row = fetch_one("SELECT * FROM environments WHERE id=%s AND tenant_id=%s", (env_id, tenant_id))
        if not row:
            raise HTTPException(404, "环境不存在")
        spec = _env_ssh_spec_from_row(row)
        if not spec.hostname:
            raise HTTPException(400, "该环境未配置 IP，无法 SSH 登录")
        if not spec.username:
            raise HTTPException(400, "该环境未配置登录用户名，请先在「环境配置」补上")
        try:
            workspace_ssh.validate_host_spec(spec.hostname, spec.port, spec.username)
        except ValueError as exc:
            raise _bad_request(exc)
        if not spec.password:
            raise HTTPException(400, "该环境未配置密码，请先在「环境配置」补上")
        fingerprint = (row.get("config") or {}).get("sshFingerprint")
    else:
        row = _ssh_host_or_404(tenant_id, host_id)
        spec = _ssh_spec_from_row(row)
        if not spec.password and not spec.private_key:
            raise HTTPException(400, "该主机未存凭证，请先编辑补上密码或私钥")
        if not row.get("host_key_fingerprint"):
            raise HTTPException(400, "该主机尚未信任 host key：请先在主机列表「测试连接」")
        fingerprint = row.get("host_key_fingerprint")
    try:
        cols = max(2, min(int(body.get("cols") or 120), 500))
        rows = max(1, min(int(body.get("rows") or 30), 200))
    except (TypeError, ValueError):
        raise HTTPException(400, "cols/rows 必须是整数")
    is_env = host_id.startswith("env-")
    loop = asyncio.get_running_loop()

    def _connect():
        # 主 loop 随闭包带入（_open 在线程池里跑，读协程要投回主 loop）。
        # 环境未 pin 指纹：首连先 probe 拿指纹（TOFU），再按该指纹建会话。
        if is_env and fingerprint is None:
            probed = workspace_ssh.probe_host(spec)
            _pin_env_fingerprint(tenant_id, host_id[len("env-"):], probed["fingerprint"])
            return workspace_ssh.open_session(
                tenant_id, str(ctx.user["id"]), spec, cols, rows,
                host_key_fingerprint=probed["fingerprint"], loop=loop,
            )
        return workspace_ssh.open_session(
            tenant_id, str(ctx.user["id"]), spec, cols, rows,
            host_key_fingerprint=fingerprint, loop=loop,
        )

    try:
        session = await loop.run_in_executor(None, _connect)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.ssh_session_opened", {"hostId": host_id, "sessionId": session.id})
    return {"sessionId": session.id, "snapshot": session.snapshot(), "info": session.info()}


@router.get("/workspace/ssh/sessions/{sid}/frames")
async def ssh_frames(
    tenant_id: str,
    sid: str,
    wait: float = Query(default=15, ge=0, le=30),
    attach: bool = Query(default=False),
    user: dict = Depends(get_current_user),
):
    """SSH 帧长轮询（语义与本地终端 frames 完全一致）。"""
    load_tenant_context(user, tenant_id)
    session = workspace_ssh.get(sid)
    if not _own_ssh_session(session, tenant_id, user):
        return {"frames": [{"type": "exit", "sequence": 0, "info": {"id": sid, "state": "exited", "exitCode": None}}], "info": None}
    frames: list[dict] = []
    if attach:
        frames.append(session.snapshot())
        if session.pending_count() > 0:
            frames.extend(await session.frames(0))
            return {"frames": frames, "info": session.info()}
    frames.extend(await session.frames(wait))
    return {"frames": frames, "info": session.info()}


@router.post("/workspace/ssh/sessions/{sid}/input")
def ssh_input(
    tenant_id: str,
    sid: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id)
    session = workspace_ssh.get(sid)
    if _own_ssh_session(session, tenant_id, user):
        data = body.get("data")
        if isinstance(data, str):
            session.write(data)
    return {"ok": True}


@router.post("/workspace/ssh/sessions/{sid}/resize")
def ssh_resize(
    tenant_id: str,
    sid: str,
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id)
    session = workspace_ssh.get(sid)
    if _own_ssh_session(session, tenant_id, user):
        try:
            cols = int(body.get("cols") or 0)
            rows = int(body.get("rows") or 0)
        except (TypeError, ValueError):
            return {"ok": False}
        if 2 <= cols <= 500 and 1 <= rows <= 200:
            session.resize(cols, rows)
    return {"ok": True}


@router.post("/workspace/ssh/sessions/{sid}/close")
async def ssh_session_close(
    tenant_id: str,
    sid: str,
    user: dict = Depends(get_current_user),
):
    """断开 SSH 会话（关 tab 即断连接；shell 生命周期归本连接）。"""
    ctx = load_tenant_context(user, tenant_id)
    session = workspace_ssh.get(sid)
    if not _own_ssh_session(session, tenant_id, user):
        return {"ok": False}
    closed = await workspace_ssh.close_session(sid)
    if closed:
        log_activity(ctx, "workspace.ssh_session_closed", {"sessionId": sid})
    return {"ok": closed}



# --- 工作台插件安装态（插件管理 + 安装制）------------------------------------
#
# 右栏 Studio 区是插件槽位：工作台（dev/game/video…）是编译期打包的可信代码，
# 「安装」是租户级启用动作（落库本表），不是下载执行。注册表白名单与前端
# registry.ts 同源维护（新增工作台 = 前端注册表加一行 + 这里加一个 id）。
# 默认不装：新租户/存量租户初始安装态为空，Studio 区显示引导空态，管理员
# 在插件管理按需安装。个人激活态（上次用的工作台）另存 localStorage。

# 编译期注册表白名单（与前端 src/components/workbench/host/registry.ts 对齐）。
# game 已升级为 business（业务工作台，0017 迁移改存量安装行）；game 端点
# 保留但不再进白名单——存量租户安装态自动迁移，前端渲染业务工作台。
# 展示顺序（插件管理列表/切换器）：business 在 dev 前（业务工作台是主入口）。
WORKBENCH_PLUGIN_ORDER = ["business", "dev", "design", "video"]
WORKBENCH_PLUGIN_IDS = set(WORKBENCH_PLUGIN_ORDER)
# 内置插件：安装后不可卸载（API 400），只能停用——防止误删基础工作台。
WORKBENCH_BUILTIN_PLUGIN_IDS = {"dev", "business", "design"}


def _plugin_row(tenant_id: str, plugin_id: str) -> dict | None:
    return fetch_one(
        "SELECT * FROM workbench_plugins WHERE tenant_id = %s AND plugin_id = %s",
        (tenant_id, plugin_id),
    )


@router.get("/workspace/plugins")
def plugins_list(tenant_id: str, user: dict = Depends(get_current_user)):
    """注册表元数据 LEFT JOIN 安装态（插件管理列表：全部插件 + 各自状态）。"""
    load_tenant_context(user, tenant_id)
    rows = {
        r["plugin_id"]: r
        for r in fetch_all(
            "SELECT * FROM workbench_plugins WHERE tenant_id = %s", (tenant_id,)
        )
    }
    items = []
    for pid in WORKBENCH_PLUGIN_ORDER:
        row = rows.get(pid)
        items.append({
            "pluginId": pid,
            "installed": row is not None,
            "enabled": bool(row["enabled"]) if row else False,
            "builtin": pid in WORKBENCH_BUILTIN_PLUGIN_IDS,
            "installedAt": row["installed_at"].isoformat() if row else None,
            "installedBy": str(row["installed_by"]) if row and row.get("installed_by") else None,
        })
    return {"items": items}


@router.get("/workspace/plugins/installed")
def plugins_installed(tenant_id: str, user: dict = Depends(get_current_user)):
    """轻量端点：已安装且启用的 plugin_id 列表（Studio 区启动时拉）。

    按 WORKBENCH_PLUGIN_ORDER 排序（business 在 dev 前）——installed_at
    顺序受安装时间影响（迁移补装/手动安装先后不定），不作为展示顺序。"""
    load_tenant_context(user, tenant_id)
    rows = fetch_all(
        "SELECT plugin_id FROM workbench_plugins WHERE tenant_id = %s AND enabled",
        (tenant_id,),
    )
    enabled = {r["plugin_id"] for r in rows if r["plugin_id"] in WORKBENCH_PLUGIN_IDS}
    return {"items": [pid for pid in WORKBENCH_PLUGIN_ORDER if pid in enabled]}


@router.post("/workspace/plugins/{plugin_id}/install")
def plugin_install(tenant_id: str, plugin_id: str, user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "role.manage")
    if plugin_id not in WORKBENCH_PLUGIN_IDS:
        raise HTTPException(400, "未知的工作台插件")
    row = _plugin_row(tenant_id, plugin_id)
    if row is None:
        row = fetch_one(
            "INSERT INTO workbench_plugins (tenant_id, plugin_id, enabled, installed_by) "
            "VALUES (%s, %s, TRUE, %s) RETURNING *",
            (tenant_id, plugin_id, user["id"]),
        )
        log_activity(ctx, "workspace.plugin_installed", {"pluginId": plugin_id})
    elif not row["enabled"]:
        # 停用过的「装回」= 重新启用（安装语义 = 确保已装且启用；幂等 no-op
        # 仅对已启用行成立）。否则测试/前端无法用 install 恢复停用的插件。
        execute(
            "UPDATE workbench_plugins SET enabled = TRUE "
            "WHERE tenant_id = %s AND plugin_id = %s",
            (tenant_id, plugin_id),
        )
        row = {**row, "enabled": True}
        log_activity(ctx, "workspace.plugin_enabled", {"pluginId": plugin_id, "via": "install"})
    return {"pluginId": plugin_id, "installed": True, "enabled": bool(row["enabled"])}


@router.post("/workspace/plugins/{plugin_id}/uninstall")
def plugin_uninstall(tenant_id: str, plugin_id: str, user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "role.manage")
    if plugin_id not in WORKBENCH_PLUGIN_IDS:
        raise HTTPException(400, "未知的工作台插件")
    if plugin_id in WORKBENCH_BUILTIN_PLUGIN_IDS:
        raise HTTPException(400, "内置插件不可卸载，只能停用")
    row = _plugin_row(tenant_id, plugin_id)
    if row is not None:
        execute("DELETE FROM workbench_plugins WHERE tenant_id = %s AND plugin_id = %s",
                (tenant_id, plugin_id))
        log_activity(ctx, "workspace.plugin_uninstalled", {"pluginId": plugin_id})
    return {"pluginId": plugin_id, "installed": False}


@router.post("/workspace/plugins/{plugin_id}/enable")
def plugin_enable(tenant_id: str, plugin_id: str, user: dict = Depends(get_current_user)):
    return _plugin_set_enabled(tenant_id, plugin_id, user, True)


@router.post("/workspace/plugins/{plugin_id}/disable")
def plugin_disable(tenant_id: str, plugin_id: str, user: dict = Depends(get_current_user)):
    return _plugin_set_enabled(tenant_id, plugin_id, user, False)


def _plugin_set_enabled(tenant_id: str, plugin_id: str, user: dict, enabled: bool) -> dict:
    ctx = load_tenant_context(user, tenant_id, "role.manage")
    if plugin_id not in WORKBENCH_PLUGIN_IDS:
        raise HTTPException(400, "未知的工作台插件")
    row = _plugin_row(tenant_id, plugin_id)
    if row is None:
        raise HTTPException(404, "插件尚未安装")
    if bool(row["enabled"]) != enabled:
        execute(
            "UPDATE workbench_plugins SET enabled = %s "
            "WHERE tenant_id = %s AND plugin_id = %s",
            (enabled, tenant_id, plugin_id),
        )
        log_activity(ctx, "workspace.plugin_enabled" if enabled else "workspace.plugin_disabled",
                     {"pluginId": plugin_id})
    return {"pluginId": plugin_id, "installed": True, "enabled": enabled}

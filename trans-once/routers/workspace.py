"""研发工作台——本地工作区（文件树 / 读写 / 条目操作 / git 状态）。

「本地」= 平台服务器本机工作区（每租户每用户一个根，惰性初始化）；
迭代 5 接入 SSH 远端时在此层扩展 transport。所有路径经 workspace_fs
消毒锚定，ValueError 统一转 400。
"""
from fastapi import APIRouter, Body, Depends, HTTPException, Query

import storage
import workspace_fs
import workspace_git
import workspace_publish
from deps import get_current_user, load_tenant_context, log_activity

router = APIRouter(prefix="/api/tenants/{tenant_id}", tags=["workspace"])


def _bad_request(exc: ValueError) -> HTTPException:
    return HTTPException(400, str(exc))


@router.get("/workspace/tree")
def tree(tenant_id: str, path: str = Query(default=""), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "workspace.read")
    root = workspace_fs.workspace_root(tenant_id, str(ctx.user["id"]))
    try:
        entries = workspace_fs.list_dir(root, path)
    except ValueError as exc:
        raise _bad_request(exc)
    return {"path": path, "entries": entries}


@router.get("/workspace/git-status")
def git_status(tenant_id: str, user: dict = Depends(get_current_user)):
    load_tenant_context(user, tenant_id, "workspace.read")
    root = workspace_fs.workspace_root(tenant_id, str(user["id"]))
    return workspace_git.git_status(root)


@router.get("/workspace/file")
def read_file(tenant_id: str, path: str = Query(...), user: dict = Depends(get_current_user)):
    load_tenant_context(user, tenant_id, "workspace.read")
    root = workspace_fs.workspace_root(tenant_id, str(user["id"]))
    try:
        data = workspace_fs.read_file(root, path)
    except ValueError as exc:
        raise _bad_request(exc)
    return {"path": path, **data}


@router.put("/workspace/file")
def write_file(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    path = (body.get("path") or "").strip()
    content = body.get("content")
    if not path or not isinstance(content, str):
        raise HTTPException(400, "path 与 content 为必填")
    load_tenant_context(user, tenant_id, "workspace.write")
    root = workspace_fs.workspace_root(tenant_id, str(user["id"]))
    try:
        result = workspace_fs.write_file_atomic(root, path, content)
    except ValueError as exc:
        raise _bad_request(exc)
    return {"path": path, **result}


@router.post("/workspace/entries")
def create_entry(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    parent = (body.get("parentPath") or "").strip()
    name = (body.get("name") or "").strip()
    kind = body.get("type")
    if not name or kind not in ("file", "dir"):
        raise HTTPException(400, "name 必填且 type 取 file/dir")
    load_tenant_context(user, tenant_id, "workspace.write")
    root = workspace_fs.workspace_root(tenant_id, str(user["id"]))
    try:
        workspace_fs.create_entry(root, parent, name, kind == "dir")
    except ValueError as exc:
        raise _bad_request(exc)
    return {"ok": True}


@router.post("/workspace/entries/rename")
def rename_entry(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    path = (body.get("path") or "").strip()
    new_name = (body.get("newName") or "").strip()
    if not path or not new_name:
        raise HTTPException(400, "path 与 newName 为必填")
    ctx = load_tenant_context(user, tenant_id, "workspace.write")
    root = workspace_fs.workspace_root(tenant_id, str(ctx.user["id"]))
    try:
        workspace_fs.rename_entry(root, path, new_name)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.entry_renamed", {"path": path, "newName": new_name})
    return {"ok": True}


@router.post("/workspace/publish")
def publish(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    path = (body.get("path") or "").strip()
    name = (body.get("name") or "").strip() or None
    requirement_id = (body.get("requirementId") or "").strip() or None
    if not path:
        raise HTTPException(400, "path 为必填")
    ctx = load_tenant_context(user, tenant_id, "artifact.upload")
    root = workspace_fs.workspace_root(tenant_id, str(ctx.user["id"]))
    try:
        artifact = workspace_publish.publish_path(ctx, root, path, name, requirement_id)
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
def delete_entry(tenant_id: str, path: str = Query(...), user: dict = Depends(get_current_user)):
    if not path.strip():
        raise HTTPException(400, "工作区根不可删除")
    ctx = load_tenant_context(user, tenant_id, "workspace.write")
    root = workspace_fs.workspace_root(tenant_id, str(ctx.user["id"]))
    try:
        workspace_fs.delete_entry(root, path)
    except ValueError as exc:
        raise _bad_request(exc)
    log_activity(ctx, "workspace.entry_deleted", {"path": path})
    return {"ok": True}

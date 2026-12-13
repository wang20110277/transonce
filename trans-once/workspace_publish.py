"""工作区成果发布——本地工作区打包上传远程制品仓（MinIO）。

目录 → 流式 zip；单文件 → 原文直传。SHA-256 边写边算，超
MINIO_MAX_ARTIFACT_BYTES 立即中断（不无限累积内存）。落点复用
迭代 1 的 artifacts 表（type='workspace'）与 storage.put_stream，
无新表无迁移。
"""
from __future__ import annotations

import hashlib
import io
import mimetypes
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

import config
import db
import serializers
import storage
import workspace_fs

# zip 内单条目读取块大小。
_CHUNK = 1024 * 1024


def publish_path(ctx, root: Path, rel_path: str, name: str | None, requirement_id: str | None) -> dict:
    """打包 root 内 rel_path 并上传；返回序列化后的 artifact 行。

    ValueError（路径越界/不存在/名称非法/目录为空/超限）由路由层转 400。
    """
    target = workspace_fs.resolve_in_root(root, rel_path)
    if not target.exists():
        raise ValueError("路径不存在")
    is_dir = target.is_dir()
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    final_name = (name or "").strip() or (
        f"{target.name}-{stamp}.zip" if is_dir else target.name
    )
    workspace_fs.assert_single_segment(final_name)

    artifact_id = uuid.uuid4()
    key = storage.artifact_key(str(ctx.tenant["id"]), str(artifact_id), final_name)
    cap = config.MINIO_MAX_ARTIFACT_BYTES
    sha = hashlib.sha256()
    buf = io.BytesIO()
    if is_dir:
        content_type = "application/zip"
        member_count = 0
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for member in sorted(p for p in target.rglob("*") if p.is_file()):
                rel = member.relative_to(target).as_posix()
                member_count += 1
                with zf.open(rel, "w") as dst, member.open("rb") as src:
                    while True:
                        chunk = src.read(_CHUNK)
                        if not chunk:
                            break
                        _account(buf, chunk, cap)
                        dst.write(chunk)
        if member_count == 0:
            raise ValueError("目录为空，无内容可发布")
        # checksum 描述「可下载对象」：对最终 zip 字节实算，而非成员内容
        # （与迭代 1 制品上传语义一致，下载方可直接 sha256 校验）。
        sha = hashlib.sha256(buf.getbuffer())
    else:
        content_type = mimetypes.guess_type(final_name)[0] or "application/octet-stream"
        if target.stat().st_size == 0:
            raise ValueError("文件为空")
        # 分块读 + 边读边记账：超限在读取中途即中断，不整读大文件进内存。
        with target.open("rb") as src:
            while True:
                chunk = src.read(_CHUNK)
                if not chunk:
                    break
                _account(buf, chunk, cap)
                sha.update(chunk)
                buf.write(chunk)

    size = buf.getbuffer().nbytes
    buf.seek(0)
    storage.put_stream(key, buf, size, content_type)

    try:
        row = db.execute_returning(
            """INSERT INTO artifacts
               (id, tenant_id, requirement_id, name, type, version, content, checksum,
                status, repo_url, storage_key, size_bytes, content_type, uploaded_by, uploaded_at)
               VALUES (%s, %s, %s, %s, 'workspace', %s, NULL, %s, 'ready', NULL, %s, %s, %s, %s, now())
               RETURNING *""",
            (
                str(artifact_id), ctx.tenant["id"], requirement_id, final_name, "v0.1.0",
                f"sha256:{sha.hexdigest()}", key, size, content_type, ctx.user["id"],
            ),
        )
    except Exception as e:
        storage.remove(key)  # 行没建成，回滚对象，不留孤儿
        raise RuntimeError(f"制品记录写入失败: {e}") from e
    return serializers.artifact(row)


def _account(buf: io.BytesIO, chunk: bytes, cap: int) -> None:
    """写前记账：累计超限立即中断，杜绝大目录把内存撑爆。"""
    if buf.tell() + len(chunk) > cap:
        raise ValueError(f"打包内容超出制品大小上限 {cap // (1024 * 1024)} MiB")

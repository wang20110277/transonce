"""artifacts: object-storage columns for uploaded files; artifact.upload permission

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-09
"""
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

# 只追加新权限给需要的系统预设角色（做法同 0004/0010，已有租户的自定义角色不受影响）。
ROLE_PERM_APPENDS = [
    ("租户管理员", ["artifact.upload"]),
    ("研发工程师", ["artifact.upload"]),
    ("DevOps 工程师", ["artifact.upload"]),
]


def upgrade() -> None:
    # 上传型制品：对象键、体积、MIME 类型与上传人；content/checksum 沿用旧列。
    op.execute("ALTER TABLE artifacts ADD COLUMN storage_key TEXT")
    op.execute("ALTER TABLE artifacts ADD COLUMN size_bytes BIGINT")
    op.execute("ALTER TABLE artifacts ADD COLUMN content_type TEXT")
    op.execute(
        "ALTER TABLE artifacts ADD COLUMN uploaded_by UUID REFERENCES users(id) ON DELETE SET NULL"
    )
    # 有对象的制品优先按对象时间排序；无对象的（生成型制品）仍按创建时间。
    op.execute("ALTER TABLE artifacts ADD COLUMN uploaded_at TIMESTAMPTZ")
    for name, perms in ROLE_PERM_APPENDS:
        joined = ", ".join(f'"{p}"' for p in perms)
        op.execute(
            f"UPDATE roles SET permissions = permissions || '[{joined}]'::jsonb"
            f" WHERE is_system AND name = '{name}'"
        )


def downgrade() -> None:
    for name, perms in ROLE_PERM_APPENDS:
        joined = ", ".join(f'"{p}"' for p in perms)
        op.execute(
            f"UPDATE roles SET permissions = permissions - '{perms[0]}'"
            f" WHERE is_system AND name = '{name}'"
        )
    op.execute("ALTER TABLE artifacts DROP COLUMN IF EXISTS uploaded_at")
    op.execute("ALTER TABLE artifacts DROP COLUMN IF EXISTS uploaded_by")
    op.execute("ALTER TABLE artifacts DROP COLUMN IF EXISTS content_type")
    op.execute("ALTER TABLE artifacts DROP COLUMN IF EXISTS size_bytes")
    op.execute("ALTER TABLE artifacts DROP COLUMN IF EXISTS storage_key")

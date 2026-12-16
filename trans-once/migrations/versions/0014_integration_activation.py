"""integrations: per-connection activation switches + integrations menu

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-16

统一集成配置页的基础：
- gitlab_connections / jenkins_connections 各加 is_active（同一租户同一
  类型最多一条激活；激活的那条是各业务面的默认连接）；
- 已有行幂等回填：该类型首条连接自动置为激活，避免升级后所有租户
  「没有激活连接」；
- 权限点 integrations（集成配置菜单）追加给 DevOps 工程师（租户管理员
  经 ALL_PERMISSIONS 自然获得）。
"""
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

ROLE_PERM_APPENDS = [("DevOps 工程师", ["integrations"])]


def upgrade() -> None:
    for table in ("gitlab_connections", "jenkins_connections"):
        op.execute(f"ALTER TABLE {table} ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT FALSE")
        # 幂等回填：该租户该类型还没有激活连接时，把最早的一条置为激活。
        op.execute(
            f"""UPDATE {table} c SET is_active = TRUE
                WHERE NOT EXISTS (
                    SELECT 1 FROM {table} c2
                    WHERE c2.tenant_id = c.tenant_id AND c2.is_active
                )
                AND c.created_at = (
                    SELECT MIN(c3.created_at) FROM {table} c3 WHERE c3.tenant_id = c.tenant_id
                )"""
        )
    for name, perms in ROLE_PERM_APPENDS:
        joined = ", ".join(f'"{p}"' for p in perms)
        op.execute(
            f"UPDATE roles SET permissions = permissions || '[{joined}]'::jsonb"
            f" WHERE is_system AND name = '{name}'"
        )


def downgrade() -> None:
    op.execute("ALTER TABLE jenkins_connections DROP COLUMN IF EXISTS is_active")
    op.execute("ALTER TABLE gitlab_connections DROP COLUMN IF EXISTS is_active")

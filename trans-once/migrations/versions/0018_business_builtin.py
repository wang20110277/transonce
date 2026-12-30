"""Business workbench becomes builtin (seed install rows)

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-30

业务工作台（business）升级为内置插件：与 dev 同级——安装后不可卸载
（API 400），只能停用。本迁移给所有存量租户补装 business 行（enabled=TRUE，
installed_by 置空表示系统预装）；新租户建租户时由 seed 逻辑补装（与 dev
一致）。dev/business 均内置后，「默认空态」语义调整为「内置插件已装，
非内置插件不装」。
"""
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 存量租户补装 business（内置默认启用；已装的不动——保留启停态）。
    op.execute(
        """
        INSERT INTO workbench_plugins (tenant_id, plugin_id, enabled)
        SELECT t.id, 'business', TRUE
        FROM tenants t
        WHERE NOT EXISTS (
            SELECT 1 FROM workbench_plugins p
            WHERE p.tenant_id = t.id AND p.plugin_id = 'business'
        )
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM workbench_plugins WHERE plugin_id = 'business'")

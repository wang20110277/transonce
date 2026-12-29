"""Workbench plugins (tenant-level install state)

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-29

工作台插件化（插件管理 + 安装制）：右栏 Studio 区改为插件槽位，工作台
（dev/game/video…）成为可安装/卸载/启停的插件。本表只存**租户级安装态**
（管理员装，全员可见）；插件代码随前端构建编译期打包，「安装」是启用
动作不是下载执行。个人激活态（上次用的工作台）另存 localStorage。

- 默认不装：迁移只建表，不种子任何插件——新租户与存量租户初始安装态
  为空，Studio 区显示引导空态，由管理员在插件管理按需安装（产品决策）。
- 卸载语义 = 删行（无插件数据，仅偏好行）；dev 标记内置，安装后不可
  卸载（API 拒绝）只能停用。
"""
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """CREATE TABLE workbench_plugins (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            plugin_id TEXT NOT NULL,
            enabled BOOLEAN NOT NULL DEFAULT TRUE,
            installed_by UUID REFERENCES users(id) ON DELETE SET NULL,
            installed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, plugin_id)
        )"""
    )
    op.execute(
        "CREATE INDEX idx_workbench_plugins_tenant ON workbench_plugins (tenant_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS workbench_plugins")

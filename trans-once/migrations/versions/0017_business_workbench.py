"""Business workbench plugin rename (game -> business)

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-30

游戏工作台升级为业务工作台：插件 id 从 game 改为 business。本迁移把存量
租户的安装态行原位改名（installed_by/enabled/installed_at 全保留），个人
激活态存 localStorage 由前端读取时兼容（读 business 失败回落 game）。

game 插件代码与后端 /workspace/game/* 端点保留（不破坏性删除），只是不再
出现在注册表白名单——存量安装行迁移后指向 business，前端渲染业务工作台。
"""
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 存量 game 安装行 → business（保留安装人/时间/启停态；冲突行删除——
    # UNIQUE(tenant_id, plugin_id) 下同租户不可能同时有两行，防御性清理）。
    op.execute(
        """
        UPDATE workbench_plugins SET plugin_id = 'business'
        WHERE plugin_id = 'game'
          AND NOT EXISTS (
            SELECT 1 FROM workbench_plugins p2
            WHERE p2.tenant_id = workbench_plugins.tenant_id
              AND p2.plugin_id = 'business'
          )
        """
    )
    op.execute("DELETE FROM workbench_plugins WHERE plugin_id = 'game'")


def downgrade() -> None:
    op.execute(
        """
        UPDATE workbench_plugins SET plugin_id = 'game'
        WHERE plugin_id = 'business'
          AND NOT EXISTS (
            SELECT 1 FROM workbench_plugins p2
            WHERE p2.tenant_id = workbench_plugins.tenant_id
              AND p2.plugin_id = 'game'
          )
        """
    )
    op.execute("DELETE FROM workbench_plugins WHERE plugin_id = 'business'")

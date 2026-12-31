"""将设计工作台标识简化为 design，作为内置插件预装。"""
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 保留旧安装记录的启停状态和安装人；已有新标识时以新记录为准。
    op.execute("""
        DELETE FROM workbench_plugins old USING workbench_plugins current_plugin
        WHERE old.tenant_id = current_plugin.tenant_id
          AND old.plugin_id = 'design-studio' AND current_plugin.plugin_id = 'design'
    """)
    op.execute("UPDATE workbench_plugins SET plugin_id = 'design' WHERE plugin_id = 'design-studio'")
    op.execute("""
        INSERT INTO workbench_plugins (tenant_id, plugin_id, enabled)
        SELECT id, 'design', TRUE FROM tenants
        ON CONFLICT (tenant_id, plugin_id) DO NOTHING
    """)


def downgrade() -> None:
    op.execute("DELETE FROM workbench_plugins WHERE plugin_id = 'design' AND installed_by IS NULL")
    op.execute("UPDATE workbench_plugins SET plugin_id = 'design-studio' WHERE plugin_id = 'design'")

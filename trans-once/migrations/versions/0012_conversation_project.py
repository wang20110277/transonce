"""conversations: optional project linkage for the local workbench tree

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-14

本地工作台左栏以「项目 → 对话」组织：会话可选归属一个项目。
- project_id 可空（NULL = 未分组对话，仍在对话历史中列出）；
- 项目删除时置空（ON DELETE SET NULL），对话与消息不丢。
"""
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE conversations ADD COLUMN project_id UUID"
        " REFERENCES projects(id) ON DELETE SET NULL"
    )
    # 项目内对话列表 + 项目侧计数都走 (project_id, updated_at)。
    op.execute(
        "CREATE INDEX idx_conversations_project_updated"
        " ON conversations (project_id, updated_at DESC)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_conversations_project_updated")
    op.execute("ALTER TABLE conversations DROP COLUMN IF EXISTS project_id")

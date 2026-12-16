"""CI/CD: Jenkins connections and pipeline-to-job binding

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-16

Jenkins 集成沿用 GitLab 连接的模式（凭证加密入库、连接时实测凭据）：
- jenkins_connections：租户级 Jenkins 实例连接（baseUrl + 用户名 + API Token）；
- pipelines.jenkins_connection_id / jenkins_job：流水线可选绑定一个真实
  Jenkins 任务，绑定时 run 不再只做模拟记录，而是真实触发并跟踪构建；
- 权限点 ci.manage（连接管理）追加给「DevOps 工程师」与「租户管理员」
  系统预设角色（租户管理员取 ALL_PERMISSIONS，无需单独追加）。
"""
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

# 已有租户保留自己的角色：只把新权限追加给对应的系统预设角色（做法同 0004/0010）。
ROLE_PERM_APPENDS = [("DevOps 工程师", ["ci.manage"])]


def upgrade() -> None:
    op.execute(
        """CREATE TABLE jenkins_connections (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            base_url TEXT NOT NULL,
            username TEXT NOT NULL,
            token_enc TEXT NOT NULL,
            account TEXT,
            insecure_tls BOOLEAN NOT NULL DEFAULT FALSE,
            status TEXT NOT NULL DEFAULT 'active',
            last_error TEXT,
            last_sync_at TIMESTAMPTZ,
            created_by UUID REFERENCES users(id) ON DELETE SET NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )"""
    )
    op.execute(
        "CREATE INDEX idx_jenkins_connections_tenant ON jenkins_connections (tenant_id, created_at)"
    )
    op.execute(
        """ALTER TABLE pipelines
           ADD COLUMN jenkins_connection_id UUID
             REFERENCES jenkins_connections(id) ON DELETE SET NULL,
           ADD COLUMN jenkins_job TEXT"""
    )
    # 真实 Jenkins run 的构建定位：排队超时收尾为 running 的 run 可据此继续同步。
    op.execute(
        """ALTER TABLE pipeline_runs
           ADD COLUMN jenkins_build_number INT,
           ADD COLUMN jenkins_build_url TEXT"""
    )
    for name, perms in ROLE_PERM_APPENDS:
        joined = ", ".join(f'"{p}"' for p in perms)
        op.execute(
            f"UPDATE roles SET permissions = permissions || '[{joined}]'::jsonb"
            f" WHERE is_system AND name = '{name}'"
        )


def downgrade() -> None:
    op.execute("ALTER TABLE pipeline_runs DROP COLUMN IF EXISTS jenkins_build_url")
    op.execute("ALTER TABLE pipeline_runs DROP COLUMN IF EXISTS jenkins_build_number")
    op.execute("ALTER TABLE pipelines DROP COLUMN IF EXISTS jenkins_job")
    op.execute("ALTER TABLE pipelines DROP COLUMN IF EXISTS jenkins_connection_id")
    op.execute("DROP TABLE IF EXISTS jenkins_connections")

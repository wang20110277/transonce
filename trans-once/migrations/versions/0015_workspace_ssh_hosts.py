"""Workspace SSH hosts and ssh terminal sessions

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-19

本地工作台「SSH 远程」：租户级 SSH 主机档案（凭证加密入库，密码或私钥
二选一）+ host key 首连 pin 的指纹列。SSH 会话本身不落库（与本地 PTY
终端一致：进程生命周期归后端，前端视图可拆卸重接）。
- ssh_hosts：租户内按需共享的远程主机（name/hostname/port/username/
  password_enc/private_key_enc/private_key_passphrase_enc/host_key指纹/
  last_probe_* 探测状态）；
- 建主机时的「测试连接」写 last_probe_*（成功/失败原因），用户可以在
  列表里直接看到最近一次连通状态；
- 表按 (tenant_id, created_at) 索引；行删除只影响档案，不影响已连接的
  活会话（会话持的是解密后的参数）。
"""
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """CREATE TABLE ssh_hosts (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            hostname TEXT NOT NULL,
            port INT NOT NULL DEFAULT 22,
            username TEXT NOT NULL,
            password_enc TEXT,
            private_key_enc TEXT,
            private_key_passphrase_enc TEXT,
            host_key_fingerprint TEXT,
            last_probe_ok BOOLEAN,
            last_probe_at TIMESTAMPTZ,
            last_probe_error TEXT,
            created_by UUID REFERENCES users(id) ON DELETE SET NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )"""
    )
    op.execute(
        "CREATE INDEX idx_ssh_hosts_tenant ON ssh_hosts (tenant_id, created_at)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ssh_hosts")

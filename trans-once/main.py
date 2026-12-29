"""TransOnce backend — multi-tenant, agent-orchestrated SDLC platform.

Run:  python3 -m uvicorn main:app --app-dir trans-once --port 9005 --reload
Schema: alembic upgrade head (trans-once/migrations).
"""
import logging
from contextlib import asynccontextmanager

from dotenv import load_dotenv

load_dotenv()  # must run before db/agents read env vars

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import agents
import db
import storage
from config import CORS_ORIGINS, SEED_ADMIN
from routers import (
    agent_runtime, agentchat, auth, ci, coderepos, devops, integrations,
    pipeline, projects, prometheus, tenants, workspace,
)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("transonce")


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        db.recover_stale_runs()
    except Exception as e:
        log.warning("stale run recovery skipped: %s", e)
    # MinIO 桶幂等初始化：已存在则跳过；实例不可达时只告警，API 照常启动
    # （上传/下载路由在用到时报 502，与「基础设施缺席不拖垮后端」的原则一致）。
    if not storage.ensure_bucket():
        log.warning("MinIO unreachable — artifact upload/download disabled until it returns")
    if SEED_ADMIN:
        try:
            import seed
            seed.seed()
        except Exception as e:  # keep the API bootable; surface the reason
            log.warning("admin bootstrap skipped/failed: %s", e)
    yield
    # 关停本地工作台拉起的 dev server：它们是本进程的子进程，
    # 不回收会泄漏端口与进程（workspace_dev.stop_all 幂等）。
    import workspace_dev

    workspace_dev.stop_all()
    # 移动预览（flutter run）同理：进程组 + 帧泵一并回收。
    import workspace_mobile

    workspace_mobile.stop_all()
    # 游戏静态预览服务（game 工作台）：服务线程 + socket 一并回收。
    import workspace_game

    workspace_game.stop_all()
    # 终端 PTY 同理：lifespan 退出时杀掉全部会话（幂等）。
    import workspace_terminal

    await workspace_terminal.stop_all()
    # SSH 远程会话：断开全部连接（幂等）。
    import workspace_ssh

    await workspace_ssh.stop_all()


app = FastAPI(title="transonce", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(agent_runtime.router)
app.include_router(tenants.router)
app.include_router(projects.router)
app.include_router(pipeline.router)
app.include_router(devops.router)
# Prometheus 查询代理与告警同步挂在 devops 的 /api/tenants/{tid} 前缀下。
app.include_router(prometheus.router)
app.include_router(coderepos.router)
app.include_router(ci.router)
app.include_router(integrations.router)
app.include_router(agentchat.router)
app.include_router(workspace.router)


@app.get("/")
def root():
    return {"app": "transonce", "ok": True, "version": "1.0.0"}


@app.post("/api/workspace/shutdown")
def workspace_shutdown():
    """桌面壳退出钩子（will-quit 无认证调用）：回收移动预览资源。

    停全部移动预览会话——flutter run 进程、H264 视频流、模拟器
    （adb emu kill / simctl shutdown——软渲染模拟器常驻 20-40% CPU，
    应用退出不关会一直占着宿主机）。

    安全性：仅本机回环语义的生命周期接口（与 /api/health 同级），
    非业务操作、无租户数据；生产部署若暴露公网须由反代屏蔽本端点。"""
    import workspace_mobile

    workspace_mobile.stop_all()
    return {"ok": True}


@app.get("/api/health")
def health():
    return {"ok": True, "provider": agents.get_provider()}

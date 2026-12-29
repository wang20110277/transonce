# TransOnce

一站式、多租户、Agent 编排的软件研发交付平台。把 **会议纪要 → 需求 → 原型/架构 → 任务 → 编码 → 测试 → 制品 → CI/CD → 部署 → 监控告警** 串成一条可追溯的链路，人类成员与各自的专属 Agent 在同一租户内协作。

```
会议纪要 ──提取──▶ 需求 ──设计──▶ 原型 + 架构
                    │
                    └──拆解──▶ 研发任务 ──Agent 执行──▶ 代码制品
                                                        │
        监控告警 ◀──健康检查── 部署 ◀──发布── 流水线 ◀──测试 ◀──┘
```

## 核心能力

- **多租户**：用户可搜索团队并申请加入；租户管理员可直接添加成员；超级管理员可管理所有租户（租户创建仅限超级管理员）。所有业务数据按 `tenant_id` 隔离。
- **租户级 RBAC**：每个租户维护自己的角色与权限，菜单权限与敏感操作权限分离（成员管理、角色管理、密钥查看、生产发布、监控维护、告警通道配置、代码库管理/审批）。
- **个人 Agent**：成员加入租户后自动获得专属 Agent，在统一对话框中以本人权限执行需求设计、拆解、编码、测试、部署与巡检。
- **登录治理**：支持微软认证登录（Microsoft Entra ID / Azure AD）与**通用 OIDC 单点登录**（Keycloak / Casdoor / Authing / Okta / Google 等，自动发现端点，配置 Issuer + Client 即用）、**LDAP/AD 域账号登录**（plain / StartTLS / LDAPS 复 Bind 校验密码，首次登录自动建号并限建号频率）；超级管理员可随时开关密码登录、自助注册与各三方登录。三方登录按邮箱匹配账号，不存在则自动注册（无密码账号，可在个人设置中补设密码）；关闭密码登录后仅超级管理员保留密码登录逃生口，防止误锁。登录页本地记录近期登录账号，点击即可回填；桌面客户端经 RFC 8252 本机回环在系统浏览器完成三方登录授权。
- **个人设置**：登录后可自助修改姓名、登录邮箱与密码。
- **人工闸门**：环境 IP/密码由人工维护并加密存储；查看明文密钥需要 `secret.read`；生产发布需要 `deploy.production`。
- **完整交付链**：会议提取、原型/架构 JSON、任务看板、Agent 运行记录、制品文件、流水线阶段与日志、部署记录、健康检查与告警。
- **告警通知**：在「配置 → 告警配置」里添加钉钉 / 企微 / 飞书群机器人通道，监控告警、手工录入的问题和状态变化自动推送到群；推送记录可查、失败可重发。有告警中心权限的成员可以录入问题并指定要通知的人。环境配置可以标注操作系统（Linux / Windows）。
- **本地工作台**：登录即可用的全屏研发工作台——文件树/编辑器（新建/重命名/移动/删除/上传）、Git 全操作（status/log/diff/分支/暂存/提交/推送/拉取/回滚，porcelain v2 着色）、PTY 终端（帧式输出长轮询，进程归后端、刷新重连不断线）、Web dev server 托管、移动预览（Flutter Android/iOS 模拟器自动启动与回收、adb/simctl 帧泵镜像、Android screenrecord H264 实时视频流 + WebCodecs 解码、点击注入交互）、一键打包发布到制品仓；另有 SSH 远程主机面板（主机档案与密钥加密落库、交互终端）。
- **CI/CD（Jenkins）**：「集成配置」添加 Jenkins 连接（API Token 加密落库），流水线绑定 Jenkins job 真实触发构建，构建状态同步回流水线视图。
- **监控（Prometheus）**：「集成配置」添加 Prometheus 端点（Basic Auth、自签名 TLS 可跳过校验），运维监控页直接 PromQL 即时/区间查询、浏览 metrics 与 targets，监控探针支持 PromQL 表达式。
- **集成配置**：GitLab / Jenkins / MinIO / Prometheus 外部连接统一在「集成配置」页落库管理（密钥加密存储、接口只返回掩码、多连接可激活切换）；MinIO 未配置时回退 `.env` 存量配置。
- **代码管理**：租户可关联 GitLab（真实 API 同步；自签名/IP 证书的实例可按连接跳过 TLS 校验），成员浏览全部代码库——管理员令牌同步时自动改为全量可见（含未加入的 internal/private 项目），按访客/报告者/开发者/管理员申请权限，管理员审批、撤销并留痕审计；「项目与系统」的代码库可直接从同步目录选取，名称/地址/分支自动带出。
- **Agent 运行时（transcode）**：默认经 [ACP 协议](https://agentclientprotocol.com/) 驱动本地 `transcode` CLI——流式对话、真实工具执行、按运行隔离的临时工作区；可选 `claude` / `opencode` CLI。

## 技术栈

| 层 | 选型 |
|---|---|
| 前端 | Vite 6 + React 19 + TypeScript + Tailwind 4 + shadcn/Base UI + lucide-react |
| 前端状态 | `useSyncExternalStore` 轻量 store（会话 + 租户工作区），原生 `fetch` API 客户端 |
| 后端 | Python 3.12 + FastAPI + uvicorn |
| 数据库 | PostgreSQL（库名 **`transonce`**），`psycopg2` 直连，Alembic 迁移 |
| 认证 | 标准库 PBKDF2-HMAC-SHA256 密码哈希 + HMAC-SHA256 签名令牌 |
| Agent | `transcode`（默认，ACP 协议子进程）/ `claude`（Claude Code CLI）/ `opencode`（opencode CLI） |
| 加密 | 环境密码与 GitLab 令牌使用 `SECRET_KEY` 派生密钥流加密落库（MVP，生产建议替换 KMS/Vault） |
| 桌面端 | Electron（自定义 `app://` 协议 + 主进程内 `/api`、`/asr` 代理） |
| 本地工作台 | 文件树/编辑器 + Git porcelain v2 + PTY 终端（帧式长轮询）+ paramiko SSH |
| 移动预览 | Flutter run 托管（Android/iOS 模拟器自动启停）+ adb/simctl 帧泵 + screenrecord H264 SSE 流 + WebCodecs 解码 |

## 目录结构

```
trans-once-web-ui/
  components/ui/          # shadcn 基础组件（alias @ 指向 trans-once-web-ui/）
  src/App.tsx             # 登录门禁、租户门禁、权限菜单、页面路由
  src/views/              # 工作台、项目、需求、代码管理、制品、流水线、环境、监控、告警、告警配置、集成配置、智能体、本地工作台
  src/components/         # 登录、租户选择、团队管理、会议、研发、测试、部署、Agent 对话、个人/平台设置
  src/components/workbench/ # 本地工作台组件：FileTree/Editor/DiffView/GitPanel/TerminalPanel/SshPanel/MobilePreview/FormSwitcher
  src/lib/session.ts      # 认证 / 当前租户 / 权限判断
  src/lib/store.ts        # 租户工作区数据加载与刷新、askAgent 事件
  src/services/api.ts     # 全部后端 API
trans-once/
  main.py                 # FastAPI 应用、启动时迁移检查 + 种子数据
  config.py               # 环境变量、权限目录、角色预设
  deps.py                 # 认证依赖、租户上下文、权限校验、审计日志
  security.py             # 密码哈希、令牌签发/校验、字段加密
  orchestration.py        # Agent 动作、autopilot、部署闸门、聊天意图路由（prototype 原型 / runserver 预览分流）
  agents.py               # Provider 解析与分发（transcode ACP / claude / opencode）
  acp_agent.py            # transcode ACP 客户端（换行分隔 JSON-RPC over stdio）
  microsoft_client.py     # 微软 Entra ID 登录（授权码 + id_token 校验）
  oidc_client.py          # 通用 OIDC（发现、授权、令牌交换）
  ldap_client.py          # LDAP/AD 域账号校验（plain / StartTLS / LDAPS）
  platform_settings.py    # 平台级登录方式开关（密码/注册/微软/OIDC/LDAP）
  net_guard.py            # 监控 URL 出站校验（防内网探测）
  notifiers.py            # 告警消息：钉钉 / 企微 / 飞书的消息体、加签、发送（不碰数据库）
  alert_notify.py         # 告警推送：筛选通道、并行发送、写推送记录
  storage.py              # MinIO 对象存储封装（制品上传 / 下载 / 预签名 / 删除）
  workspace_fs.py         # 本地工作区路径消毒 / 原子读写 / 目录树
  workspace_git.py        # Git porcelain v2 解析与分支/暂存/提交/推送
  workspace_publish.py    # 工作区文件打包上传制品仓
  workspace_dev.py        # Web dev server 托管（启动/状态/日志/停止）
  workspace_project.py    # 项目技术栈识别 + flutter/adb/simctl 设备发现
  workspace_mobile.py     # 移动预览托管（flutter run + 帧泵/H264 流 + tap 注入 + 模拟器生命周期）
  workspace_terminal.py   # PTY 终端会话（帧式输出长轮询，进程归后端）
  workspace_ssh.py        # SSH 远程主机（paramiko 会话 + 主机档案加密落库）
  routers/                # auth / tenants / projects / pipeline / devops / coderepos / ci / integrations / prometheus / workspace / agentchat / agent_runtime
  gitlab_client.py        # GitLab REST 客户端（stdlib urllib）
  jenkins_client.py       # Jenkins REST 客户端（job 发现 / 触发 / 构建状态同步）
  prometheus_client.py    # Prometheus API 客户端（查询 / metrics / targets，走激活端点）
  migrations/versions/    # 0001 初始链路 … 0015 工作台 SSH 主机（多租户 + RBAC + Agent + 平台表 + 告警通道 + 制品仓 + Jenkins 连接 + 集成激活 + SSH 主机）
  seed.py                 # 幂等初始化超级管理员（不再造演示数据）
  asr_service/            # 可选 ASR 微服务（FunASR，独立依赖，监听 8001）
  tests/smoke.py          # 端到端冒烟测试（stdlib）
  tests/workspace_flow.py # 本地工作台离线测试（路径消毒/原子写/git 解析/发布/原型意图）
  tests/mobile_flow.py    # 移动工作台离线测试（项目识别/设备解析/flutter 注册表/runserver 分流）
  tests/terminal_flow.py  # 终端帧协议测试
  tests/ssh_flow.py       # SSH 主机档案测试
  tests/ldap_flow.py      # LDAP 登录离线测试（过滤器转义/UAC/设置校验/建号限流）
  tests/microsoft_flow.py # 微软登录回调离线测试
  tests/notifiers_flow.py # 告警消息（签名 / 消息体 / 掩码 / 发送）离线测试
  tests/storage_flow.py   # 制品存储（上传校验 / checksum / 下载回退）离线测试
trans-once-desktop/
  electron/main.js        # Electron 主进程：app:// 协议加载 dist/ 并代理 /api、/asr
  README.md               # 桌面客户端使用说明
docs/roadmap.md           # 迭代路线与实施记录
```

## 本地启动

### 1. 数据库

确保 PostgreSQL 可访问，并创建数据库：

```bash
createdb transonce
# 或：psql -c 'CREATE DATABASE transonce;'
```

默认连接串为 `postgresql://postgres:postgres@localhost:5432/transonce`，如需修改写入 `trans-once/.env`。

### 2. 后端

```bash
pip3 install -r trans-once/requirements.txt

cp trans-once/.env.example trans-once/.env
# 编辑 DATABASE_URL / AGENT_PROVIDER / SECRET_KEY

cd trans-once
python3 -m alembic upgrade head
cd ..

./trans-once/start.sh      # 后台启动，固定监听 http://localhost:9005，日志在 trans-once/logs/
```

后端端口固定在 `9005`，前端代理也指向该端口。`start.sh` 使用 conda 环境 `transonce`（Python 3.12）中的解释器；也可直接 `cd trans-once && python3 -m uvicorn main:app --port 9005`。

启动时会自动执行 `seed.py`：只创建超级管理员（以 `ADMIN_EMAIL` 幂等，重复启动不会重复插入），不生成任何演示数据；租户、成员、项目等全部由用户自行创建。旧版本种子写入的演示租户与演示账号由迁移 `0007` 清除。

制品上传依赖 MinIO（`docker compose up -d` 即起本地实例，桶在后端启动时幂等创建）。连接在「集成配置」页落库管理（端点/密钥加密存储，可配多端点并激活切换）；数据库无配置时回退 `trans-once/.env` 的 `MINIO_*` 存量配置。MinIO 未启动时后端照常运行，仅上传/下载接口报 502。

### 3. 前端

```bash
cd trans-once-web-ui
npm install
npm run dev          # http://localhost:3002（固定端口，占用则启动失败）
```

Vite 固定监听 `http://localhost:3002`（`strictPort`，端口被占用时直接报错，不会漂移），并将 `/api` 代理到 `http://localhost:9005`、`/asr` 代理到 `http://localhost:8001`（ASR 微服务可选，未启动不影响其他功能）。

### 4. 桌面客户端（Electron，可选）

```bash
cd trans-once-web-ui && npm run build   # 先产出 dist/

cd ../trans-once-desktop
npm install
npm start                               # 需后端已启动；或 TRANSONCE_AUTOSTART=1 npm start
```

客户端通过自定义 `app://` 协议加载前端构建产物，并把 `/api`、`/asr` 代理到本地后端（前端零改动）。启动时等待后端健康检查通过，未就绪则停留在引导页自动重试。详见 `trans-once-desktop/README.md`（含开发模式、冒烟验证与 DMG 打包）。

## 初始账号

| 账号 | 密码 | 身份 | 说明 |
|---|---|---|---|
| `admin@transonce.local` | `admin123` | 超级管理员 | 由 `seed.py` 幂等创建（`ADMIN_EMAIL` / `ADMIN_PASSWORD` 可改），登录后可创建租户并邀请成员 |

其余账号用注册页创建，然后在「团队选择」中搜索租户并提交加入申请，由租户管理员审批（或由管理员在团队管理中直接添加）。被拒绝后可再次申请。

## 权限模型

权限分为两组：

- **菜单权限**：`dashboard`、`projects`、`meetings`、`requirements`、`design`、`development`、`testing`、`repos`、`artifacts`、`pipelines`、`integrations`、`deployment`、`environments`、`monitoring`、`alerts`、`agents`、`team`
- **敏感操作**：`member.manage`、`role.manage`、`agent.manage`、`env.manage`、`secret.read`、`deploy.production`、`monitor.manage`、`repo.manage`（关联/同步 GitLab）、`repo.approve`（审批代码库权限）、`ci.manage`（Jenkins 连接管理）、`alert.channel.manage`（告警通道配置）、`artifact.upload`（上传制品文件）

执行规则：

- 租户管理员与超级管理员在租户内拥有全部权限。
- 普通成员只看到角色包含的菜单；后端每个路由通过 `load_tenant_context(user, tenant_id, permission)` 再次校验，不能靠隐藏菜单绕过。
- 环境接口只返回掩码；`POST /environments/{id}/reveal` 需要 `secret.read` 并写入审计日志。
- 发布到 `production` 环境时，`orchestration.deploy_artifact` 强制要求 `deploy.production`，否则返回 403。
- GitLab 访问令牌加密落库、接口只返回掩码；关联/同步连接需要 `repo.manage`，审批权限申请需要 `repo.approve`。
- Jenkins 连接与流水线绑定需要 `ci.manage`；上传制品文件需要 `artifact.upload`。
- 本地工作台面向登录成员开放（登录即可用，不设菜单权限点）；SSH 主机档案与私钥口令加密落库、接口只返回掩码。
- 所有写操作与 Agent 动作写入 `activity_events`，工作台按租户展示时间线。

## Agent 配置

`trans-once/.env`：

```env
AGENT_PROVIDER=transcode     # transcode（默认，ACP） | claude | opencode
AGENT_EXECUTION_MODE=text    # text | agentic（见下方执行方式）
AGENT_TIMEOUT_MS=180000
AGENT_AGENTIC_TIMEOUT_MS=600000
```

- `transcode`（默认）：安装 `npm i -g @trans-ai/trans-code`（需本机有 Bun，入口为 `#!/usr/bin/env bun`），后端经 ACP 协议（`transcode acp`）驱动。模型与 API Key 推荐直接运行 `transcode` 在 REPL 中执行 `models` 命令切换并填写——配置保存在 `~/.transcode.json`，对 ACP 路径同样生效；也可用 `TRANSCODE_MODEL` + 对应 provider 环境变量（如 `DEEPSEEK_API_KEY`）配置。后端找不到 transcode CLI 时会显式报错（不再静默回退）。
- `claude`：调用 `claude --print`，需先在本机完成 Claude Code 登录。
- `opencode`：调用 `opencode run`，需先配置 opencode。
- `auto`：跟随 `AGENT_PROVIDER` 的显式值；Agent 级配置可选择 `auto|transcode|claude|opencode`。
- 执行方式 `AGENT_EXECUTION_MODE`：
  - `text`（默认）：一次性 JSON 生成，禁用 CLI 工具，行为确定，适合演示与 CI。
  - `agentic`：与 Multica 本地 agent 相同的运行方式——每次运行分配独立临时工作目录、写入运行契约文件（`CLAUDE.md` / `AGENTS.md`）、开放工具自主执行、放宽超时（`AGENT_AGENTIC_TIMEOUT_MS`，默认 10 分钟）。子进程环境白名单与工作目录隔离保证 agent 无法接触数据库与密钥。

每个租户内可查看/编辑自己的 Agent（名称、Provider、模型、提示词、工具集），也可重置为默认。Agent 以所属用户权限执行，无法读取环境明文密钥，也无法绕过生产发布审批。`GET /api/agent-runtime` 返回本机已安装的 CLI 与可用模型，供前端下拉选择。对话意图路由内置 `prototype`（生成零依赖单页原型包落工作区、实时预览）与 `runserver`（按项目类型分流 Web dev server / 移动预览链路）等本地工作台动作。

## 验证

```bash
# 后端（需服务已启动并完成种子）
python3 trans-once/tests/smoke.py

# 分节快速回归（改动相关代码后）
SMOKE_ONLY=workspace python3 trans-once/tests/smoke.py    # 本地工作台（含 SSH/移动）
SMOKE_ONLY=jenkins python3 trans-once/tests/smoke.py      # Jenkins CI
SMOKE_ONLY=prometheus python3 trans-once/tests/smoke.py   # Prometheus 监控
SMOKE_ONLY=integrations python3 trans-once/tests/smoke.py # 集成配置
SMOKE_ONLY=alerts python3 trans-once/tests/smoke.py       # 告警通知
SMOKE_ONLY=artifacts python3 trans-once/tests/smoke.py    # 制品存储

# 离线测试（不联网、不连数据库）
python3 trans-once/tests/workspace_flow.py
python3 trans-once/tests/mobile_flow.py
python3 trans-once/tests/terminal_flow.py
python3 trans-once/tests/ssh_flow.py
python3 trans-once/tests/ldap_flow.py
python3 trans-once/tests/microsoft_flow.py
python3 trans-once/tests/notifiers_flow.py
python3 trans-once/tests/storage_flow.py

# 前端类型检查与生产构建
cd trans-once-web-ui
npm run lint
npm run build
```

`trans-once/tests/smoke.py` 覆盖健康检查、登录、租户成员关系、未知租户拒绝、工作台统计、原型 JSON 有效性、角色权限边界、环境密钥掩码/查看、生产部署闸门、监控检查、告警通道与群推送（钉钉 / 企微 / 飞书，内置假机器人）、手工录入问题与重发、监控告警联动、环境操作系统、Agent 对话、会议提取预览与权限目录、个人设置自助、登录方式配置开关、微软登录 URL 构建与通用 OIDC 全链路（内置迷你 IdP：发现→授权→回调→自动注册）、制品对象存储（上传 → checksum 实算比对 → 预签名下载 → 跨租户隔离 → 删除后对象消失；后端或 MinIO 不可达时该节 SKIP）、Jenkins CI（内置假 Jenkins 服务端：连接/任务发现/绑定/触发/状态同步）、集成配置（GitLab/Jenkins/存储连接与激活切换）、Prometheus（内置假 Prometheus 服务端：端点激活/查询/metrics/targets/探针同步）、本地工作台（文件树/读写/git 状态/发布）、SSH 主机档案与移动预览状态机，共 300 余项检查（以脚本输出的汇总行为准）。冒烟脚本会一次性创建并重复使用自己需要的夹具（冒烟租户、账号、环境、告警通道等）；除此之外不破坏已有数据，但会查看一次环境密钥（写一条审计日志）、执行监控检查（留下已解决的告警）、新建并删除一个临时对话、处理一条代码库权限申请、改写后再还原冒烟账号的资料、上传并删除一个一次性制品文件。分节快速回归用 `SMOKE_ONLY=<节名>`（alerts / artifacts / workspace / jenkins / prometheus / integrations），原型生成加 `SMOKE_PROTOTYPE=1`（真实 Agent，可能数分钟）。

## 主要 API

所有租户内接口前缀为 `/api/tenants/{tenant_id}`。

| 模块 | 代表接口 |
|---|---|
| 认证 | `POST /api/auth/login`、`POST /api/auth/register`、`GET/PATCH /api/auth/me`、`GET /api/auth/config`、`GET/PUT /api/auth/settings`（超管）、`POST /api/auth/microsoft/start|callback`、`POST /api/auth/oidc/start|callback`、`POST /api/auth/ldap/login` |
| 租户 | `GET /api/tenants`、`GET /api/tenants/discover`、`POST /api/tenants`（超管）、`GET /api/tenants/{id}`、`GET /api/tenants/{id}/dashboard`、`GET /api/tenants/{id}/activity` |
| 成员/角色 | `GET/POST /members`、`PATCH/DELETE /members/{uid}`、`GET/POST /roles`、`PATCH/DELETE /roles/{rid}`、`/join-requests`（申请/审批/拒绝） |
| 智能体 | `GET /agents`、`PATCH /agents/{id}`、`POST /agents/reset`、`GET /api/agent-runtime` |
| 项目/系统 | `/projects`、`/projects/{id}/systems`、`/systems/{id}/codebases` |
| 会议/需求 | `/meetings`、`/meetings/{id}/extract`、`/requirements`、`/requirements/{id}/design|breakdown|code|test|autopilot` |
| 任务/测试 | `/tasks`、`/tasks/{id}/status`、`/tasks/{id}/run`、`/test-runs`、`/agent-runs` |
| 制品/流水线 | `/artifacts`、`POST /artifacts/upload`（multipart 落 MinIO，`artifact.upload` 权限）、`GET /artifacts/{id}/download`（302 预签名，5 分钟有效）、`GET /artifacts/{id}/file`（体积/类型）、`/artifacts/{id}/release`、`/pipelines`、`/pipelines/{id}/run`、`/pipeline-runs` |
| 代码管理 | `/gitlab/connections`、`/gitlab/connections/{id}/sync`、`/repos`、`/repos/{id}/access-requests`、`/repo-access-requests`（列表/审批/拒绝）、`DELETE /repos/{id}/access/{uid}` |
| 集成配置 | `GET/POST /integrations`、`POST /integrations/gitlab|jenkins/connections`、`PATCH/DELETE /integrations/{kind}/connections/{id}`、`POST /integrations/{kind}/connections/{id}/activate`、`POST /integrations/storage/endpoints`（含 PUT/DELETE/activate）、`POST /integrations/storage/test` |
| CI（Jenkins） | `GET/POST /jenkins/connections`、`PATCH/DELETE /jenkins/connections/{id}`、`GET /jenkins/connections/{id}/jobs`、`POST /jenkins/connections/{id}/test`、`PUT /pipelines/{id}/jenkins`、`GET /pipelines/{id}/jenkins/last-build` |
| 监控（Prometheus） | `POST /integrations/prometheus/endpoints`（含 PUT/DELETE/activate）、`POST /integrations/prometheus/test`、`GET /monitors/prometheus/query|query-range|metrics|targets`、`POST /monitors/prometheus/sync` |
| 本地工作台 | `/workspace/tree`、`GET/PUT /workspace/file`、`POST /workspace/entries`（rename/move/delete）、`POST /workspace/publish`、`/workspace/git-*`（status/log/diff/branch/stage/commit/push/pull/reset/discard/init）、`POST /workspace/dev/start|stop`、`GET /workspace/dev/status|logs`、`GET /workspace/project-type`、`GET /workspace/devices` |
| 移动预览 | `POST /workspace/mobile/start|stop`、`GET /workspace/mobile/status|logs|frame|frame-wait`、`POST /workspace/mobile/tap`、`POST /workspace/mobile/stream/start|stop`、`GET /workspace/mobile/stream|stream/status` |
| 终端/SSH | `GET/POST /workspace/terminals`、`GET /workspace/terminals/{sid}/frames`、`POST /workspace/terminals/{sid}/input|resize|close`、`GET/POST /workspace/ssh/hosts`、`PUT/DELETE /workspace/ssh/hosts/{id}`、`POST /workspace/ssh/hosts/{id}/probe`、`GET/POST /workspace/ssh/sessions`、`GET /workspace/ssh/sessions/{sid}/frames`、`POST /workspace/ssh/sessions/{sid}/input|resize|close` |
| 环境/部署 | `/environments`、`/environments/{id}/reveal`、`/deployments` |
| 监控/告警 | `/monitors`、`/monitors/{id}/check`、`/monitors/check-all`、`/alerts`、`POST /alerts`（录入问题）、`PATCH /alerts/{id}`、`POST /alerts/{id}/resend`（重发） |
| 告警通道 | `GET/POST /alert-channels`、`PATCH/DELETE /alert-channels/{id}`、`POST /alert-channels/{id}/test`、`GET /alert-channels/deliveries`（地址和密钥只返回掩码） |
| Agent 对话 | `/conversations`、`/conversations/{id}/messages`、`POST /chat` |

交互式文档：后端启动后访问 `http://localhost:9005/docs`。

## 当前阶段

已完成：多租户与 RBAC、个人 Agent、会议提取、需求设计与拆解、任务执行、代码/测试/制品、流水线、部署闸门、环境密钥、监控告警、告警通知（钉钉 / 企微 / 飞书群机器人）、审计时间线、GitLab 代码管理与权限申请审批、微软 / 通用 OIDC / LDAP 登录与登录方式开关、个人设置、transcode（ACP）默认 Agent 运行时、MinIO 制品仓（上传 / 预签名下载 / 追溯 / 对象清理）、Jenkins CI 真实流水线、Prometheus 监控数据源、统一集成配置、本地工作台（文件/Git/终端/dev server/移动预览/SSH）、前端全量接入真实 API。

后续可扩展：GitLab 权限代发（审批通过后以令牌调用 Members API 直接开通）、WebSocket 流式 Agent 输出、Jenkins CI/CD 深化（多 job 编排/参数化构建）、KMS/Vault、租户级配额与账单、生产发布审批流（当前为权限闸门 + 人工操作）、移动预览真机调试（见 docs/roadmap.md）。

## License

[Apache License 2.0](./LICENSE) — Copyright 2026 TransOnce contributors


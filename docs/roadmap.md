# 迭代路线：DevOps 工作台（Jenkins CI/CD · 研发/测试工作台 · MinIO 制品）

> 2026-12-09 规划。目标：把「会议纪要 → 需求 → 原型/架构 → 任务 → 编码 → 测试 → 制品 → CI/CD → 部署 → 监控告警」链路中当前缺失的**真实执行层**补齐——CI/CD 接 Jenkins、研发/测试提供文件/Git/终端/本地文件工作台、制品落本地 MinIO 对象存储。
> 参考实现：`/Users/lindaw/Documents/devops/sidebar`（DSH-better-sidebar）的 file / git / terminal / upload 模块；SSH 远程层参考 `/Users/lindaw/Documents/agents/ZCode` 的 ssh-backend / sshAuth / transportAdapter 分层（2026-12-10 调研）。

## 一、现状盘点（差距）

| 能力 | 现状 | 差距 |
|---|---|---|
| CI/CD | `pipelines` + `pipeline_runs` 表已建，`orchestration.run_pipeline` 逐阶段写死 `exit 0`（`simulated: true`） | 无真实执行引擎；未接 Jenkins |
| 制品 | `artifacts` 表（版本 + 校验和），前端只有「发布」 | 无上传/下载 API，无对象存储 |
| MinIO | `docker-compose.yml` 已起容器（127.0.0.1:9000/9001） | 后端零引用；`.env` 无 MINIO_* 项；**compose 密码 `minioadmin` 与目标密码 `minioadmin123` 不一致** |
| 研发工作台 | `DevelopmentBoard`、`CodeRepos`（仅 GitLab 项目同步 + 访问审批） | 无文件树 / Git 操作 / 终端 / 本地文件打开 |
| 测试 | `TestingCenter` 展示 `test_runs`，需求一键生成测试 | 无真实测试执行入口（依赖 CI） |
| 终端 | 无 WebSocket / PTY 代码 | 全缺 |

sidebar 可复用的设计资产（`src/` 下）：`fs-tree.ts`（懒加载目录树 + 目录缓存失效）、`fs-operations.ts`（**上传 temp sibling + rename 原子落盘**、Windows 重命名竞争重试预算、单段名校验）、`git.ts`（**spawn 系统 git、porcelain v2 `-z`、numstat**，无库无状态）、`path-security.ts`（相对路径消毒）、`terminal-client.ts`（宿主 PTY 结构化读取）、`client/FileTree.tsx` / `upload.ts` / `tasks-view` 等前端组件。

**安全差异必须保留**：sidebar 按用户要求移除了工作区限制（"No workspace containment any more"），但 TransOnce 是多租户平台——所有路径必须锚定在会话工作区根内，拒绝绝对路径 / `.` / `..` / 空段，会话根本身不可改名删除。

## 二、迭代总览

```
迭代 0  基础对齐（半天）
迭代 1  MinIO 制品仓：上传 / 下载 / 追溯          —— 一切制品的落点
迭代 2  研发测试工作台：文件 · Git · 终端 · 本地    —— 与迭代 1 可并行
迭代 3  Jenkins CI/CD：真实流水线                 —— 产物回传 MinIO（依赖迭代 1）
迭代 4  测试执行与全链路闭环                       —— 依赖 1+2+3
迭代 5  SSH 远程主机接入                          —— 依赖 2（工作台远端化）
迭代 6  原型 Studio：代码即原型 · Web/App 渲染切换 —— 独立，可提前插空
```

依赖关系：3 的制品归档依赖 1；4 的测试触发依赖 3；2 独立，可与 1 并行开工。5 复用 2 的文件树/终端/Git 语义，把「本机工作区」换到「SSH 远端工作区」，并与 1 的制品上传共用传输抽象。6 完全独立（原型包即 artifacts 的新 type，无新表无新迁移），可与任意迭代并行，也适合作为 2/3 等待外部条件（Jenkins token、workspace 语义落地）期间的插空项。

**外部环境（已确认，2026-12-09 探测均 200 可达）**：Jenkins `http://182.92.151.228:8080/`，GitLab `http://182.92.151.228/`（同一台服务器）；本地 MinIO `http://127.0.0.1:9000`（minioadmin / minioadmin123）。待补：Jenkins API Token、GitLab Access Token（连接已有机制，按租户配）、Jenkins job 内 clone 地址形式（同机内网还是公网回环）。SSH 远程目标即 Jenkins/GitLab 所在的 `182.92.151.228`（Linux x86_64，密码认证可登录）——迭代 5 的首选联调主机，同一台机器还能验证「远端跑 CI 所需依赖」的真实场景。

---

## 迭代 0：基础对齐（前置，半天）

1. **MinIO 凭证对齐**：`docker-compose.yml` 中 `MINIO_ROOT_PASSWORD` 从 `minioadmin` 改为 `minioadmin123`（与用户给定 `MINIO_SECRET_KEY` 一致）；healthcheck 的 `mc ready local` 在部分镜像版本不可用，改为 `curl -f http://127.0.0.1:9000/minio/health/live`。
2. **`.env` / `.env.example` 增补**：
   ```
   MINIO_ENDPOINT=http://127.0.0.1:9000
   MINIO_ACCESS_KEY=minioadmin
   MINIO_SECRET_KEY=minioadmin123
   MINIO_BUCKET=transonce
   ```
3. `config.py` 读取上述配置 + `EXECUTION_MODE` 从 `simulated` 切到 `real` 的开关语义梳理（`real` 下流水线走 Jenkins，`simulated` 保留演示链路）。
4. 首次启动幂等建桶（`seed.py` 或 lifespan 内，已存在则跳过）。

---

## 迭代 1：MinIO 制品仓（上传 / 下载 / 追溯）

**后端**
- 新增 `trans-once/storage.py`：MinIO 客户端封装（`minio` PyPI 包，或 requests 直签 S3 REST 以减依赖——推荐 `minio` 包，纯 Python）。操作仅四个：`put_stream` / `get_stream` / `presigned_get` / `remove`。
- 对象键规范：`tenants/{tenant_id}/artifacts/{artifact_id}/{filename}`——租户隔离不靠 bucket，靠键前缀 + 全部经 `load_tenant_context` 的服务端取回。
- 迁移 `0011_artifact_storage.py`：`artifacts` 增列 `storage_key TEXT`、`size_bytes BIGINT`、`content_type TEXT`、`uploaded_by UUID`；`checksum` 列沿用并在上传时以流式 SHA-256 实算（不信客户端声明）。
- 路由（`routers/devops.py` 制品节）：
  - `POST /api/tenants/{tid}/artifacts/upload`：multipart 流式接收（先落 `tempfile` 再 put_stream，`sha256` 边读边算，≤ 每租户配额，默认 2 GiB/件，平台设置可调）；单段文件名校验拒绝路径分隔符——沿用 sidebar `assertSingleSegmentName` 语义。
  - `GET /api/tenants/{tid}/artifacts/{aid}/download`：302 预签名 URL（5 分钟有效）优先；无签名能力时服务端流式代理（带 `Content-Disposition`）。
  - `DELETE` 已有，补 `storage.remove`（对象删除失败仅记日志不阻断行删除，保持幂等）。
- 权限：上传 `artifacts`（新增权限点 `artifact.upload` 归入「制品」组）；下载沿用 `artifacts`；`log_activity` 记 `artifact.uploaded` / `artifact.downloaded`（含 size 与 checksum 前缀）。

**前端**
- `Artifacts.tsx`：拖拽 + 点选上传区（复用现有 Modal 风格），上传进度（`api.ts` 增 `upload` 方法，走 `XMLHttpRequest` 拿进度事件）；列表增「下载」按钮与体积列；`api.ts` 制品节扩三个方法。

**测试**
- 离线：`tests/storage_flow.py`——mock 存储（内存 dict 客户端）跑上传校验逻辑（名字消毒、checksum 实算、配额、404）。
- 冒烟：`smoke.py` 加制品上传→下载→checksum 比对一节（后端 + MinIO 已启动时才跑，环境探测失败标记 SKIP）。

**验收**：上传一个 100 MB 文件 → 列表出现体积/checksum → 下载回来 sha256 一致 → 删除后对象存储中对象消失；无权限成员 403；跨租户取 404。

---

## 迭代 2：研发测试工作台（文件 · Git · 终端 · 打开本地）

> **2026-12-13 实施记录**：前半已落地（`docs/superpowers/plans/2026-12-13-local-workbench.md`）——独立全屏「本地工作台」三栏形态（菜单+对话历史 | Agent 对话框 | Studio：文件树/编辑器/sandbox 预览 Web/App 视口切换）、`routers/workspace` + `workspace_fs/git/publish`、`prototype` 意图实时确认渲染、上传远程制品仓桥；终端（PTY/WebSocket）与 Agent 工作区深度联动另立后续计划。远程 DevOps 界面保持不变（仅菜单加「本地工作台」入口）。

参考 sidebar 的整体形态：右侧文件树 + 可编辑查看器 + 底部终端面板 + 只读 Git Graph；但把「宿主 DSH」换成 TransOnce 后端，把「会话」换成「租户成员工作区」。

**后端**（新增 `trans-once/workspace_fs.py`、`workspace_git.py`、`routers/workspace.py`，prefix `/api/tenants/{tid}/workspace`）
- 工作区根：`{AGENT_WORKDIR 或 data/workspaces}/tenants/{tid}/{user_id}`，首次访问惰性初始化（可选 `git init`）。
- 文件树：`GET /workspace/tree?path=&depth=1` 懒加载；返回 `git` 变更着色所需的 status 映射（porcelain v2 `-z` 解析，直接移植 sidebar `git.ts` 的字段语义：index/worktree 两套增删、`HEAD` 分支行）；刷新用目录缓存失效（移植 `fs-tree.ts` 的 invalidate 语义）。
- 读写：`GET /workspace/file?path=`（流式 + 超过阈值只回前 N KB + 分页参数，参考 sidebar 超大文件分页）、`PUT /workspace/file`（原子写：temp sibling + rename，带 EOL 检测的文本编码处理可后置）；改名/删除/mkdir 均单段名校验；工作区根不可删改。
- Git 只读操作：status / log（分页 200、偏移上限 10000、分支上限 1000——照搬 sidebar 硬上限）/ branch list / numstat diff；提交信息生成走已有 Agent（`agents.py`）。
- 终端：`trans-once/pty_service.py`——Python `pty` 模块起 shell（macOS/Linux；Windows 留迭代 5+），`WebSocket /api/tenants/{tid}/workspace/terminal`（FastAPI websocket 端点，会话 token 鉴权 + 权限 `workspace.terminal`）；输入服务端按行序列化（参考 sidebar 「host serializes input across windows」的教训）；进程表记录 pid、启动者、工作区，`DELETE` 强制终止；注册到 agent run 恢复（stale pty 启动清理，对齐 lifespan 的 stale run 恢复）。
- 「打开本地」：
  - 桌面端（Electron）：`electron/main.js` 加 `workspace://` 桥 + `shell.showItemInFolder` / `shell.openPath`，IPC 由渲染进程经现有代理通道触发——前端零改动的原则通过新增专用端点保持。
  - Web 端：等价能力 = 上传（拖拽落当前目录，temp+rename 原子落盘，**带重命名竞争重试预算 8 次**——移植 sidebar `RENAME_CONTENTION` 测量结论）+ 下载 / 打包下载（`GET /workspace/archive?paths=` 打 zip 流回）。
- 权限点：`workspace.read` / `workspace.write` / `workspace.terminal`（新权限组「研发工作台」）；Git 写操作（未来 commit/push）单列 `workspace.git-write`，本迭代只读。

**前端**
- 新视图 `views/Workbench.tsx`（菜单「研发工作台」）：左文件树（懒加载 + git 着色 + 右键：重命名/删除/新建/上传/打开本地[桌面端 only]），中间查看器（首版：文本编辑 textarea + Markdown 预览，CodeMirror 引入放迭代 2.5），底部 xterm.js 终端（`@xterm/xterm`，WebSocket 直连），右侧 Git 面板（status 三组：Staged/Changes/Untracked + 只读 log 列表）。
- `api.ts` 增 `workspace` 节；`store.ts` 工作区状态（展开集、活动终端、布局持久化到 localStorage）。

**测试**
- `tests/workspace_flow.py`（离线）：路径消毒全表（绝对路径 / `..` / 空段 / 单段名含分隔符 / 根改名删除拒绝）、原子写、git porcelain 解析（fixture 仓库）、大文件分页边界。
- `smoke.py` 加工作台一节：建目录→写文件→树校验→git status 着色→（真实终端仅探测端口可达性）。

**验收**：文件树展开 10 层目录 < 300 ms（懒加载）；并发 8 个上传同目标目录零失败；git status 与 `git status --porcelain=v2` 逐字段一致；终端可用且刷新页面重连不断进程（pid 表恢复）；Web 端上传→下载字节一致。

---

## 迭代 3：Jenkins CI/CD（真实流水线）

**后端**
- GitLab 集成已就位（`gitlab_client.py`，实例 `http://182.92.151.228/`，公网可达）：现有连接同步/访问审批链路沿用；研发工作台的仓库 clone 地址优先取自 `coderepos` 同步的项目列表。Jenkins job 可直接从该 GitLab 拉代码（同一台服务器，内网互访走 `127.0.0.1` 或同网段，需用户确认 job 内 clone 地址形式）。
- `trans-once/jenkins_client.py`：REST 封装（不引 python-jenkins，按需用 requests：`/job/{name}/buildWithParameters`、`/job/{name}/{build}/api/json`、`.../consoleText`、`/crumbIssuer` CSRF）。实例地址 `http://182.92.151.228:8080/`（写入平台设置默认值，租户级可覆盖）。认证：API Token（用户名 + token，token `encrypt_secret` 加密存储）。
- 连接配置两级：平台级（`platform_settings.py`，管理员维护，默认租户共用）+ 租户级覆盖（`jenkins_connections` 表，迁移 `0012`：base_url、username、token_enc、默认 job 模板）。
- 迁移 `0012_pipelines_jenkins.py`：`pipelines` 增列 `engine TEXT DEFAULT 'simulated'`、`jenkins_job TEXT`、`params JSONB`；`pipeline_runs` 增列 `jenkins_build INT`、`jenkins_url TEXT`、`engine TEXT`。
- `orchestration.run_pipeline` 改造：`engine == 'jenkins'` 时——建 `pipeline_run`（status=running）→ 触发 `buildWithParameters`（参数：`ARTIFACT_ID`、`ARTIFACT_URL`（MinIO 预签名）、`PIPELINE_RUN_ID`、回调 token）→ 拿到队列项 → 轮询解析 build 号回填 → 终态由回调或轮询双保险写回（stages 从 Jenkins stage view API 解析，log 从 `consoleText` 拉取截断 512 KB 存 `pipeline_runs.log`）。`simulated` 引擎保留原逻辑（演示/离线）。
- Jenkins → 平台回传产物：Job 侧约定（提供 `Jenkinsfile` 模板文档）在 post 段用 `mc cp` 或 curl 预签名 PUT 归档到 `tenants/{tid}/artifacts/jenkins/{run_id}/`，平台轮询该前缀发现即落 `artifacts` 行（status=ready，source=jenkins）。
- Webhook：`POST /api/jenkins/webhook/{tenant_id}`（独立于租户鉴权链，用 per-tenant 共享密钥——迁移里加 `webhook_secret` 列，密钥只返掩码）；收到 `finalized` 事件即回填终态、stages、log 摘要。
- 构建失败 → 走已有 `alert_notify` 推租户告警通道（source=`pipeline`）。
- 权限：新增 `ci.configure`（维护连接/job 映射）；触发沿用 `pipelines`；`log_activity` 记 `pipeline.jenkins_triggered / finished`。

**前端**
- `Pipelines.tsx`：引擎标记（simulated/Jenkins）、Jenkins job 绑定表单、运行记录里 build 链接（`jenkins_url`）、console 日志抽屉（分页拉取）、失败重跑按钮；平台设置页加 Jenkins 连接卡（连通性测试按钮）。

**测试**
- `tests/jenkins_flow.py`（离线）：client 全 mock（触发参数、crumb 失败重试、webhook 签名校验、状态机 running→succeeded/failed、log 截断、simulated 引擎回归不破坏）。
- `smoke.py`：Jenkins 可达时（环境探测）加端到端一节，否则 SKIP。

**验收**：手工触发一条真实 Jenkins job → 平台运行记录实时（≤10 s 延迟）看到阶段推进与日志 → 构建产物出现在制品列表并可下载 → 构建失败触发钉钉/企微/飞书告警 → Jenkins 宕机时轮询超时优雅置 failed 而非挂死。

---

## 迭代 4：测试执行与全链路闭环

- **测试中心接 CI**：`TestingCenter` / `requirements.test` 产生的测试计划映射为 Jenkins 测试 job 触发（复用迭代 3 通道），结果回写 `test_runs`（用例级：解析 JUnit XML 附件——从 MinIO 归档前缀拉取解析）。失败用例一键建缺陷任务（走需求链路）。
- **终端 × Agent 联动**：研发工作台终端支持「Agent 在此工作区执行」（`AGENT_WORKDIR` 指到该工作区，`agentchat` 发起的命令在终端面板可见输出——打通「人机同屏」）。
- **追溯链**：统一 `trace_id` 贯穿 meeting → requirement → task → code(git commit) → build(jenkins build) → artifact(minio key) → deployment → monitor/alert；`Dashboard` 加链路视图（点任一节点看上下游）。
- **迁移 `0013`**：`test_runs` 增 `jenkins_build`、`junit_report_key`；`activity_events` 增 `trace_id` 索引列（可选）。

**验收**：一条从纪要到部署的完整链路在 Dashboard 一屏可追溯；测试失败自动告警并生成任务。

---

## 迭代 5：SSH 远程主机接入

> 2026-12-10 规划。目标：让「研发工作台」「Agent 执行」「制品/部署动作」可以落在**租户声明的远程主机**上，而不是只操作平台服务器本机目录。参考 ZCode 的分层（backend 抽象 → 认证配置 → 错误归一化 → 连接复用 registry），但 ZCode 是单机桌面应用（连接属于窗口 Host 子进程，凭据在本地密钥链），TransOnce 是多租户服务端——**连接归后端进程所有、凭据加密落库、每条查询都带 tenant_id**，这是两者的本质差异。

### 5.0 ZCode 可移植的设计资产（调研结论）

| ZCode 位置 | 设计 | 移植到 TransOnce |
|---|---|---|
| `packages/shared/src/remoteTarget.ts` | RemoteTarget 联合类型 + `stripRemoteTargetSecrets`（持久化前剥离 secret，只存 credential key） | `SSH_HOSTS` 表结构直接照此语义：列存连接参数，密码/私钥口令 `encrypt_secret` 加密列，API 只回掩码 |
| `packages/server/src/remote/sshAuth.ts` | `buildSSHConnectConfig`：密码模式禁用隐式 agent（防 MaxAuthTries 耗尽）、`tryKeyboard` 兼容 keyboard-interactive-only 主机、60s readyTimeout + 15s×3 keepalive、错误归一化（认证失败 / 握手超时 / 心跳超时 / 私钥口令错 / 2FA 不支持分文案分错误码） | Python 侧 `ssh_hosts.py` 的连接参数构造 + `_normalize_ssh_error()` 逐条对应（paramiko：`AuthenticationException` / `SSHException` / socket.timeout 分支 + banner 提示词判 2FA） |
| `packages/server/src/remote/ssh-backend.ts` | `IRemoteBackend` 接口：`detect / exec / upload / exists / readFile / onDidDisconnect`；exec 统一包 `/bin/sh`；SFTP 失败降级 exec 管道；exit/close 双事件收尾防竞态 | `trans-once/ssh_backend.py` 同名接口（Python 协议类）；上传同样 SFTP→exec 降级；detect 单 channel 探测 |
| `windowRemoteConnectionRegistry.ts` | 按 target key 去重的连接池：多 logical session 复用一条物理连接，断线驱动重连 | `ssh_backend.py` 模块级 `_pool`（host_id → backend），asyncio lock 防 ping 风暴下的重复建连 |
| `transportAdapter.ts` | direct-tcpip 端口转发优先、stdio 代理兜底 | 远端端口探测/反向通道留迭代 6+；本迭代只做 exec/SFTP，不做隧道 |
| E2E `ssh-remote-p0.ts` | 用 ssh2 起本地假 SSH server 跑全链路 | Python 侧等价物：paramiko 起本地 SSH server fixture（离线测试） |

**不移植的部分**：ZCode 的远端 daemon 部署（`~/.zcode/server` 拉起 + ingress token + WebSocket over duplex）——那是桌面 RPC 架构的产物；TransOnce 后端只需要「文件/命令/终端」原语，不需要在远端跑常驻服务。

### 5.1 数据模型（迁移 `0014_ssh_hosts.py`）

```sql
CREATE TABLE ssh_hosts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    name TEXT NOT NULL,                    -- 用户可读名称，租户内唯一
    host TEXT NOT NULL,
    port INT NOT NULL DEFAULT 22,
    username TEXT NOT NULL,
    password_enc TEXT,                     -- encrypt_secret；与 private_key 二选一
    private_key TEXT,                      -- PEM 私钥内容（非路径——服务器读不到用户本机路径）
    private_key_passphrase_enc TEXT,
    auth_method TEXT NOT NULL DEFAULT 'password',  -- password | private_key
    host_key_fingerprint TEXT,             -- SHA256:...，首次连接 TOFU 记录，之后强制比对
    default_workspace TEXT,                -- 默认远端工作目录（可 ~）
    status TEXT NOT NULL DEFAULT 'unknown',  -- unknown | reachable | unreachable
    last_checked_at TIMESTAMPTZ,
    last_error TEXT,                       -- 归一化后的失败摘要（不含敏感原文）
    created_by UUID REFERENCES users(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, name)
);
CREATE INDEX idx_ssh_hosts_tenant ON ssh_hosts(tenant_id);
```

- 凭据**只写加密列**，任何 SELECT 出口走 `_mask_host()`（密码 → `"***"`，私钥 → `"已配置"`）；泄露排查走既有 `reveal_password` 的同款模式（`secret.read` 权限 + `log_activity`）。
- **host key 校验是硬闸门**（ZCode 亦有 `remoteSshHostKey.ts` 前置探测）：首次连接记录指纹（TOFU），此后不匹配直接拒绝并标记 `status='unreachable'`、`last_error='HOST_KEY_CHANGED'`——服务器被换/IP 被复用/中间人三种场景在这里拦住，绝不自动接受新指纹。
- 复用 `environments` 的交互惯例（ZCode 的「连接配置两级：平台 + 租户」不搬——TransOnce 的 SSH 主机天然就是租户资产，无平台级共享需求）。

### 5.2 后端分层（对照 ZCode 的四层裁成三层）

ZCode 链路是 `UI → IPC Main → Host 子进程 → sshBackend`（Electron 进程边界多一层）；TransOnce 是 `路由 → 服务层 → backend`，进程边界消失但**每层职责保持同构**：

```
routers/ssh_hosts.py          ≈ ZCode preload/desktopMainIpcRemote（入口、schema 校验、权限）
ssh_hosts.py（服务层）        ≈ ZCode SourceServerConnectionManager（凭据目录 + 状态机）
ssh_backend.py（连接层）      ≈ ZCode SSHBackend + sshAuth + registry（连接池、认证、错误归一化）
远端主机
```

**`trans-once/ssh_backend.py`**（新增，纯连接层，不含任何 tenant 语义）：

```python
class SSHBackend:
    """一个 (host, port, username, credentials) 的懒连接复用体。
    对应 ZCode SSHBackend：ensure_connected / exec / upload / detect / dispose。"""

    def __init__(self, params: SSHConnectParams): ...
    async def ensure_connected(self) -> None:
        # paramiko SSHClient，banner_timeout/timeout=60s（ZCode readyTimeout 同值）
        # auth_timeout 单列 30s；MissingHostKeyPolicy=Reject，指纹由调用层先比对
    async def exec(self, command: str, timeout_s: float = 120) -> ExecResult:
        # exec_command 包 /bin/sh -c（ZCode buildPosixShellExecCommand 同语义，
        # 规避远端 fish/zsh 默认 shell）；exit code + stdout + stderr 结构化返回
    async def upload(self, local_path: str, remote_path: str, on_progress=None) -> None:
        # SFTP 优先；failure 归类 sftp-session/sftp-write → 降级 exec 管道
        # cat > remote_path（ZCode uploadViaExec），temp+rename 两段式由上层做
    async def detect(self) -> RemoteEnv:  # uname -s/-m + $HOME，一条 channel（ZCode detect 同款）
    def dispose(self) -> None: ...

# 模块级连接池 ≈ ZCode windowRemoteConnectionRegistry
_pool: dict[str, SSHBackend]          # key = (tenant_id, ssh_host_id) → host_id 唯一
_pool_lock: asyncio.Lock
# get_backend(tenant_id, ssh_host_id) → 复用或新建；dispose_host() 显式下线；
# 断线检测：下次 exec 前发 keepalive（paramiko transport.send_ignore()），
# 失败即 dispose 重连——对应 ZCode keepaliveInterval 发现半开连接的语义
```

- 依赖：`paramiko>=3.4`（requirements.txt +1；纯 Python，与 psycopg2 直连风格一致，不引 asyncssh 以免事件循环绑定）。
- paramiko 的阻塞调用全部 `asyncio.to_thread` 包装，连接/执行永不阻塞事件循环（ZCode 用 Node 异步流天然规避，Python 必须显式做）。
- 错误归一化 `_normalize_ssh_error(exc) -> dict[code, message, retryable]`：`AuthenticationException` → `ssh.auth_failed`（banner 提示含 OTP/2FA 关键词 → `ssh.mfa_unsupported`，ZCode `ADDITIONAL_VERIFICATION_PROMPT_PATTERN` 的正则移植）；`socket.timeout`/`EOFError` → `ssh.handshake_timeout`；`BadHostKeyException` → `ssh.host_key_changed`；其余 → `ssh.unreachable`。归一化结果写 `ssh_hosts.last_error` 并作为 API 错误体返回——**绝不把异常原文透给前端**（可能含用户名/内网路径）。

**`trans-once/ssh_hosts.py`**（服务层，tenant 语义 + 凭据目录 + 状态机）：

- CRUD + `test_connection`（探测即 `ensure_connected + detect`，回填 status/last_checked_at/last_error/host_key_fingerprint）。
- `run_command(tenant_id, ssh_host_id, command, workdir, timeout)`：exec + `log_activity('ssh.command', {host, workdir, 命令哈希前缀})`——命令原文可能含敏感参数，活动日志只记长度与 hash，原文按平台设置开关决定是否入 `ssh_command_logs`（默认关）。
- 网络闸门：SSH 目标必须先过 `net_guard`（把 ssh_hosts 当成 environments 的补充来源——`net_guard` 的语义是「操作员声明的目标才允许出站」，SSH 主机是租户成员声明的，同样必须走 `targets_from_environments` 同款白名单扩展：新增 `targets_from_ssh_hosts()`，拒绝链路本地/元数据地址的逻辑复用）。
- 与迭代 2 的关系：`workspace_fs.py / pty_service.py` 抽象出 `WorkspaceTransport` 协议（local | ssh 两个实现），`routers/workspace.py` 的文件树/读写/终端端点接受 `?host=<ssh_host_id>` 参数——**同一套端点，两种 transport**，这正是 ZCode `IRemoteBackend` + transportAdapter 的分层价值：上层语义不因后端换了机器而分叉。

### 5.3 远端终端（SSH channel → WebSocket）

迭代 2 的本机 PTY 是 `pty.fork` + bash；SSH 远端等价物是 paramiko `invoke_shell()`（PTY 分配在远端，`term='xterm-256color'`，窗口尺寸跟 `resize_pty` 同步）：

- `WS /api/tenants/{tid}/workspace/terminal?host=<ssh_host_id>`：token 鉴权（连接串参数，本机终端同款）+ `workspace.terminal` 权限 + host 归属校验。
- channel 读写线程 → asyncio 队列（paramiko channel 是阻塞流，`to_thread` 转发）；前端 xterm.js 协议不变（input/output/resize 三类帧）——**前端零改动**，本地/远端终端共用一个组件。
- 进程表 `agent_runs` 风格：`ssh_sessions` 内存表（host_id、pid 不可得则以 channel id 标识、启动者、workdir），lifespan 启动恢复时全部 dispose（对齐 `recover_stale_runs`——SSH channel 无法跨重启存活，恢复 = 干净下线所有池化连接 + 会话表清空，UI 侧显示「重启后请重连」）。

### 5.4 远端文件树 / 读写 / 制品联动

- 文件树、读写、git 状态着色：迭代 2 的端点加 `host` 参数走 `SSHBackend.exec / readFile`（`cat` / `test -f`，ZCode `readFile/exists` 同款）；git 操作把 `-C <本地根>` 换成 `-C <远端根>`，其余 porcelain v2 解析逻辑完全复用——**git 命令照旧字面拼接、无 shell 插值**（sidebar「paths stay literal」红线跨端不变）。
- 远端 → MinIO 制品回传：`run_command` 的产物按约定前缀（如 `~/.transonce/artifacts/<run_id>/`）用 SFTP 拉回（流式：SFTP read → MinIO put_stream 分块，不落本机盘），落到 `tenants/{tid}/artifacts/...` 键；反向（制品下发到远端）用 upload。对应 ZCode transportAdapter 的 `installOrUpdate` 资产分发语义，但去掉了 release 比对（远端不需要装 zcode runtime，只搬文件）。
- **SFTP 降级**：部分网关/受限 shell 主机禁 SFTP subsystem（ZCode 同场景），`uploadViaExec` 的 `cat > path` 管道原样移植；大文件分块 + 进度回调结构不变。

### 5.5 权限与审计

- 新权限点（入「敏感操作」组）：`ssh.manage`（主机 CRUD/凭据维护）、`ssh.execute`（跑命令/开终端）；文件树/读写沿用迭代 2 的 `workspace.read/write`，但 **`workspace.write` 命中远端主机时叠加校验 `ssh.execute`**（写远端 = 在远端执行，语义上就是执行）。
- `log_activity`：`ssh.host_created / host_tested / command_run / session_opened`；命令原文不进活动事件（见 5.2），掩码纪律与 `environments` 一致。
- 命令执行与取消走既有 agent run 网关模式：复用 `agent_runtime` 的超时/取消约定（`cancel_matching` 语义对齐——一个 SSH 会话的取消能广播到该 host 的全部在途 channel）。

### 5.6 安全边界（与 ZCode 的差异点，多租户红线）

1. **命令面收敛**：ZCode 桌面是单人自己的机器，exec 任意命令天经地义；TransOnce 的 `run_command` 必须可配置（平台设置 `SSH_ALLOW_ARBITRARY_COMMANDS`，默认 **false**——只允许工作台语义操作：文件树、读写、git 只读、终端）。开启任意命令 = 每租户管理员显式担责，`log_activity` 强制记录操作者。
2. **终端即任意命令**：开远端终端视同开启任意命令面，首次开启弹确认（前端）+ 平台设置允许租户禁用（`SSH_ALLOW_REMOTE_TERMINAL`，默认 true，多租户 SaaS 场景可一键收紧）。
3. **主机不可跨租户引用**：所有 `ssh_backend` 取用路径都先 `ssh_hosts WHERE id AND tenant_id`（同 `environments` 惯例）；连接池 key 含 tenant_id，租户 A 断连不会误伤租户 B 的同名主机。
4. **出站闸门**：见 5.2 net_guard 扩展；私钥/密码只进后端内存与加密列，日志、活动事件、错误信息全链路掩码。

### 5.7 测试与验收

**离线测试 `tests/ssh_flow.py`**（对应 ZCode `ssh-remote-p0.ts` 的本地假 server 思路）：

- fixture：paramiko 起本地 SSH server（1024 位 RSA 测试密钥，用户白名单），后台线程 accept；
- 校验全表：认证失败文案（错密码/错私钥口令/2FA banner → `ssh.mfa_unsupported`）、host key 变更拒绝（换服务器密钥重连）、`exec` 包 `/bin/sh`（远端默认 shell 设 fish 的行为回归）、SFTP 禁用降级 exec 管道、连接池复用（同 host 两请求一条连接）与断线重连（kill server 重启后自愈）、net_guard 拦截链路本地地址、掩码（API 响应无私钥明文、活动事件无命令原文）。

**冒烟（`smoke.py` 新节，`SMOKE_ONLY=ssh` 可单独跑）**：

- 环境探测：`SSH_SMOOKE_HOST/PORT/USER/PASSWORD` 环境变量提供真实主机（首选 `182.92.151.228`）时跑：建 host → test → 文件树 → 写读回环比对 → 终端 echo → 制品 SFTP 回传 checksum；探测失败标记 SKIP（与 MinIO 节同策略）。

**验收标准**：

1. 连接 `182.92.151.228`：test_connection 3 s 内返回 `reachable` + 平台/架构 + home 目录；
2. 工作台切换「本机/远端」主机，文件树、编辑、git 状态、终端四件套行为一致（前端同一组件两种 transport）；
3. 8 并发终端会话共享一条 SSH 连接（池化生效，`netstat` 单条 ESTABLISHED）；
4. 断网 10 s 再恢复：在途命令超时归 `ssh.handshake_timeout` 失败、重连后新命令成功、UI 无卡死；
5. 攻击面回归：无 `ssh.manage` 成员看不到主机列表；跨租户 host id 404；host key 变更后所有操作被拒并显式告警（走 `alert_notify`）；命令原文不出现在任何日志/事件。

### 5.8 排期与依赖

- 前置：迭代 2 的 `WorkspaceTransport` 抽象（这是唯一硬依赖，文件树/终端语义必须先在本机跑通）；迭代 1 的流式上传（SFTP→MinIO 管道复用）。
- 工作量：后端 3 天（backend+服务层 2、终端 WS 0.5、net_guard/权限 0.5），前端 1.5 天（主机管理页 + 工作台 host 切换 + 终端复用改造），测试 1.5 天（fixture server 成本最高）。合计约 1 周，排 W6。
- 风险：① paramiko 并发连接的线程模型（每 backend 一个 socket，`to_thread` 池默认容量需压测）；② 受限 shell 主机（如仅 scp 的 chroot 账户）不在首版支持面，文档显式声明；③ `182.92.151.228` 是公网主机，smoke 依赖其可用性，SKIP 语义保证不阻塞 CI。

---

## 迭代 6：原型 Studio（代码即原型 · Web/App 渲染切换）

> **2026-12-13 实施记录**：渲染核心已随本地工作台提前落地——sandbox iframe（无 `allow-same-origin`）+ Web/App(390×844) 视口切换 + 生成端尺寸上限（`workspace_flow.py` 原型节）；Studio 独立视图、多模块拼接器、manifest 目录与静态校验器全表待本迭代继续。

> 2026-12-10 规划。目标：把「需求 → 原型」一步从**描述性 JSON**升级为**可运行的单页应用**——Agent 生成的原型不再是一叠 Card/Badge（`Requirements.tsx` 的 `PrototypePanel` 只能把 pages/flows 渲染成静态卡片），而是真实的前端代码：浏览器里直接渲染、可点击交互，**Web/App 两种外壳形态一键切换**（桌面尺寸 vs 移动 App 尺寸），同一个产物。这就是「代码即原型」：原型不是图纸，是可执行的代码包；后续 `code_requirement` 的正式实现与原型共享同一套文件结构，原型 → 实现是增量演进而不是推倒重来。

### 6.0 与现状的差距

| 现状 | 差距 |
|---|---|
| `agents.design_requirement` 输出 `{prototype:{pages:[{name,purpose,components[]}]}, architecture:{...}}` 纯描述 JSON | 页面只有名字与用途，看不到界面长什么样 |
| `PrototypePanel` 把 JSON 渲染成卡片墙 | 无法交互、无法验证流程假设、无法给用户「点一遍」 |
| `code_requirement` 生成 `files:[{path,content}]` 落 `artifacts.content` | 代码只可下载/查看，无处运行预览 |
| 桌面壳 `app://` 协议只加载平台自身 `dist/` | 无第三方代码的隔离加载通道 |

### 6.1 核心决策：原型产物形态（与 ZCode 调研的呼应）

ZCode 的洞察是「远端服务把 RPC 通道借给 UI 渲染」，落到原型场景等价问题：**谁来渲染 Agent 生成的前端代码？**

```
方案 A（否决）：服务端无头浏览器截图 → 静态图
  丢交互；Chromium 依赖重；多租户下内存炸。
方案 B（否决）：沙箱 Docker 起 vite dev server per 原型
  冷启动秒级；端口管理复杂；迭代 5 的 SSH 主机面还没铺好。
方案 C（采纳）：纯前端沙箱渲染 —— 代码包结构约定为
  index.html + 一组 ES module（无构建步骤，浏览器原生 import）
  平台用 sandboxed <iframe> srcDoc 注入渲染。
```

**产物约定（Studio Bundle 规范 v1）**：

```
prototype/                    # artifacts.content 内联（沿用现有 code 型制品存储）或 storage_key 指向 zip
  index.html                  # 唯一入口：<div id="root"></div> + <script type="module" src="./main.js">
  main.js                     # 挂载逻辑；只能 import 相对路径模块
  pages/*.js                  # 每页一个模块，导出 render(el, ctx) 
  app.js                      # 简易路由/页面注册表（ZCode 风格的零依赖约定）
  theme.js                    # 设计 token（颜色/字号/间距，App/Web 模式共用）
  manifest.json               # {name, pages:[{key,title}], targets:["web","app"], version}
```

- **无构建链**：Agent 生成的是浏览器可直接执行的 ES module——「代码即原型」的字面意义；不允许 import npm 包（无 CDN 依赖，离线可渲染，供应链风险为零）。
- **双形态一个包**：`targets:["web","app"]` 声明支持形态。渲染壳在 iframe 外层提供 Web（桌面视口 1280×800 + 鼠标光标）与 App（iPhone 视口 390×844 + 顶部状态栏 + 底部 tab bar 视觉壳）两种预览容器；`theme.js` 里的响应式断点由原型代码自身用 `matchMedia`/容器查询处理（约束写进生成 prompt：同一份代码自适应两种视口，这正是真实移动端 H5 的做法）。
- **prompt 升级**（`agents.py` designer system prompt）：输出对象从 `{prototype, architecture}` 扩为 `{prototype: {summary, targets, files: [{path, content}], manifest, flows, architecture}}`——旧字段 `pages/flows` 保留在 manifest 里做目录索引，新增 `files` 为可执行包。`orchestration.design_requirement` 写入时对文件做静态校验（见 6.3 安全闸门），校验不过降级为描述性原型 + 错误说明，不整单失败。

### 6.2 后端：Studio 存储 API（新增 `routers/prototype.py`，prefix `/api/tenants/{tid}/prototypes`）

- 数据模型**不新建表**：原型包就是 `artifacts` 的新 `type='prototype'` 行（`requirement_id` 关联、`content` 内联 JSON、`checksum` 对 content 做 SHA-256）——与 code 型制品同一张表、同一套 MinIO 迁移红利（大包走 `storage_key`）。版本即 artifact 的 `version` 列，每次重新生成 force 起新行，旧版本可回看（追溯链不回退）。
- 端点：
  - `GET /prototypes?requirementId=`：列表（按需过滤，只回元信息不含 files 正文，避免列表页拖 MB 级 content）；
  - `GET /prototypes/{id}/bundle`：返回**拼接后的单文件 HTML**（服务端把 `files` 按 import 关系内联进 `index.html`，`<script type="module">` 改写为 inline module + import map 指向 blob URL……实际实现简化为：把所有 module 用 `<script type="module">` 依拓扑序内联、相对 import 重写为全局注册表调用——生成端约束模块间只经 `app.js` 单跳 import，重写器只需处理一层）；响应头 `Content-Type: text/html` + `X-Prototype-Version`；
  - `GET /prototypes/{id}/manifest`：轻量元信息（页面目录、targets、版本），供渲染壳建页签；
  - `POST /requirements/{rid}/prototype/regenerate`：`force` 重新生成（走既有 `design_requirement` agent 通道，写新 artifact 行）。
- 权限：读沿用 `design` 菜单权限；regenerate 沿用 `design`（POST 动作已在现有端点上，无需新权限点）。`log_activity('prototype.previewed')` 不记——预览是高频读操作，噪声大；`prototype.regenerated` 记。
- 拼接器放 `trans-once/prototype_bundle.py`，纯函数无状态，方便离线测试。

### 6.3 安全闸门：生成代码 ≠ 任意代码

多租户平台渲染 Agent 生成的代码，第一约束是**它不能逃出预览沙箱**（ZCode 的 SSH 迭代里「命令面收敛」是同一哲学——能力面必须显式收紧）：

1. **静态校验（写入时，`prototype_validator.py`）**：正则级规则——拒绝 `import` 外部 URL/裸包名（只允许 `./` 相对路径）、拒绝 `eval`/`new Function`/`import()` 动态导入、拒绝 `document.write`、拒绝顶层 `fetch`（原型数据一律 mock 在模块内）；`index.html` 只允许白名单标签（div/script/link 无外链）。校验失败 → 该文件剔除 + 错误清单返回给生成方（orchestration 降级路径），**永远不静默放行**。
2. **运行时沙箱（渲染时，前端 iframe）**：`<iframe sandbox="allow-scripts">`（**不带** `allow-same-origin`——srcDoc 内容因此运行在 opaque origin，拿不到平台 cookie/localStorage/API 域）；外层再叠 CSP（`Content-Security-Policy: script-src 'unsafe-inline'; connect-src 'none'; frame-ancestors 'self'`——fetch/XHR 全封，退一步双保险）。
3. **尺寸上限**：bundle ≤ 512 KB、单文件 ≤ 256 KB、文件数 ≤ 40（生成端 prompt 约束 + 校验器硬闸）；超限拒绝入库，提示重新生成（防止 Agent 失控输出把 `artifacts.content` 撑爆）。
4. **API 隔离**：原型内的「假数据」由渲染壳经 `postMessage` 注入（iframe sandbox 下 postMessage 是唯一合法通道）——平台真实数据永不进沙箱，杜绝「原型里藏一个真接口调用」的越权面。

### 6.4 前端：`views/PrototypeStudio.tsx`（新视图，菜单「原型 Studio」）

```
┌─────────────────────────────────────────────────────────┐
│ 需求选择 ▾   [v3 ▾]   ⟳ 重新生成        ─── 设计说明 ▸  │
├────────────┬──────────────────────────────┬─────────────┤
│ 页面目录    │   预览区（切换视口）          │  流程/备注   │
│ · 首页     │  ┌────────────────────────┐  │  · 登录流程  │
│ · 登录     │  │                        │  │  · 下单流程  │
│ · 订单     │  │   sandboxed iframe     │  │  · mermaid  │
│            │  │   (srcDoc=bundle)      │  │     架构图   │
│ [Web|App]  │  │                        │  │             │
│  ⟷ 视口     │  └────────────────────────┘  │             │
│            │   页面路由由 app.js 内部管理   │             │
├────────────┴──────────────────────────────┴─────────────┤
│ 代码视图：files 树 + 只读查看（textarea 起步，CodeMirror 迭代 2.5 共用） │
└─────────────────────────────────────────────────────────┘
```

- **Web/App 切换**：预览容器两形态——Web = 宽容器（`w-full max-w-5xl`，桌面光标、hover 态生效）；App = 手机壳（`w-[390px] h-[844px]` 圆角带刘海视觉、触摸光标模拟、hover 态禁用提示）。切换只改容器与交互模拟，**iframe 内容零重载**（bundle 不变，响应式由原型自身处理）；页面目录点击通过 postMessage 发路由消息。
- **渲染壳组件** `components/PrototypeRenderer.tsx`：拉 bundle → `srcDoc` → sandbox iframe；管理 Web/App 视口 class；postMessage 协议 `{type:'navigate'|'inject-mocks', ...}`。同一组件给 Studio 与（后续）需求详情页 PrototypePanel 升级复用——旧卡片墙保留为 manifest 解析失败时的降级渲染。
- **代码视图**：Studio 底部抽屉列出 `files`（树形）+ 只读内容查看；「下载 .zip」按钮（后端 `GET /prototypes/{id}/bundle?format=zip` 打包流回，复用迭代 1 的流式基建）。
- `api.ts` 增 prototypes 节四个方法；`Requirements.tsx` 的原型 Tab 加「在 Studio 中打开」跳转（带 requirementId 预选）。
- `store.ts`：Studio 布局（左栏折叠态、App/Web 记忆、代码抽屉开合）持久化 localStorage。
- 桌面端零改动（`app://` 协议下 iframe srcDoc 照常工作，`sandbox` 属性由浏览器内核强制，Electron 与 Web 一致）。

### 6.5 「代码即原型」的链路收益（为什么值得）

1. **原型 → 实现连续性**：`code_requirement` 的生成 prompt 升级为「以 prototype artifact 的 files 为起点做增量实现」（orchestration 里把最近的 prototype 行读出来注入 prompt）——正式代码从原型代码生长出来，验收标准（原型可点）成为实现基线。
2. **人机协作界面**：用户在 Studio 里点出的问题（「登录页少了忘记密码」）直接变成 requirement 修订或 dev_task——Studio 加「对此页反馈」按钮，落到既有任务链路（复用 breakdown 前的澄清机制，本迭代只做备注落库 + 活动事件，闭环到 Agent 自动改图留迭代 7）。
3. **演示成本归零**：App/Web 双形态意味着给老板看手机原型不用真机部署——一个 iframe。

### 6.6 测试与验收

**离线 `tests/prototype_flow.py`**：

- 生成端：validator 全表（外部 import / eval / 动态 import / fetch / 超尺寸 / 超文件数逐项拒绝；合法 bundle 通过）；orchestration 降级路径（校验失败不 500，返回描述性原型 + 错误清单）。
- 拼接器：多模块 import 重写正确（拓扑序、循环 import 报错）、manifest 抽取、zip 打包字节级校验。
- API：列表不带 content 正文、跨租户 404、regenerate 生成新版本行、checksum 实算。

**冒烟（`smoke.py` 新节）**：design（真 Agent 或 mock）→ 取 bundle → 断言 `<script type="module"` 内联存在、CSP 头存在、manifest 页数 ≥ 1；Studio 页面加载（前端 dev server 已起时）无 console error。

**验收**：

1. 一个含 3 页面的需求生成原型 → Studio 打开 → Web 形态点通 3 页、切 App 形态同包自适应、无外部网络请求（DevTools network 面板零请求）；
2. 恶意 bundle（含 `fetch('/api/auth/...')`）被 validator 拒绝，降级渲染描述卡片，错误清单可读；
3. 原型 512 KB 上限触发时生成方收到明确约束提示；
4. 「在 Studio 中打开」从需求页跳入且需求预选正确；
5. 版本下拉可回看 v1/v2/v3，bundle 各自独立渲染。

### 6.7 排期与依赖

- 前置：无硬依赖（不依赖迭代 1–5 的任何表/通道；与迭代 1 共用 artifacts 表但 0011 迁移只加列，prototype 行不需要新迁移——`type` 列是自由文本）。可独立于 2/3 并行，甚至可提前到 W2 插空。
- 工作量：prompt/生成端 1 天、validator+拼接器 1 天、API 0.5 天、前端 Studio + 渲染壳 2 天、测试 1 天，合计约 5.5 天，排 W7（若并行提前则 W3–W4）。
- 风险：① ES module 内联重写器边界情况（生成端约束「import 只经 app.js 单跳」大幅收窄，但循环依赖仍需检测报错）；② Agent 生成的 bundle 质量不稳定（尺寸/语法错）——validator 的降级路径就是为此设计，坏包永远不阻塞需求主流程；③ iframe srcDoc 在 Safari 的 module inline 支持差异——冒烟加 Safari 手测点，退化方案是 `blob:` URL 加载。


---

## 三、关键决策点（需要确认）

| # | 决策 | 建议 | 影响 |
|---|---|---|---|
| D1 | MinIO 凭证以 `minioadmin123` 为准 | 是（改 compose；旧卷数据无需迁移，仅密码） | 迭代 0 |
| D2 | MinIO 客户端用 `minio` PyPI 包还是裸 S3 REST | `minio` 包（成熟、分块上传免费拿） | requirements.txt +1 |
| D3 | Jenkins 实例与认证方式 | 地址 `http://182.92.151.228:8080/`（已定）；认证用 API Token + crumb 自动获取；job 命名约定待定 | 迭代 3 联调前需 token 与 job 约定 |
| D4 | Jenkins 产物回传方式：job 内推 MinIO vs 平台轮询拉 | job 内推（预签名 PUT，文档给 Jenkinsfile 模板），平台侧轮询兜底 | 迭代 3 |
| D5 | 终端范围：仅 macOS/Linux 服务器部署？ | 是（当前 darwin + Linux 服务器；Windows 节点留后） | 迭代 2 |
| D6 | 工作台编辑器：textarea 起步还是直接 CodeMirror | 迭代 2 用轻量方案，2.5 引 CodeMirror（对齐 sidebar 体验） | 前端体量 |
| D7 | sidebar 的「无工作区限制」是否照搬 | **不**——多租户必须保留工作区根锚定（安全红线） | 全程 |
| D8 | SSH 库：paramiko vs asyncssh | paramiko（纯 Python、线程模型与 psycopg2 直连风格一致；阻塞调用 `to_thread` 包装） | 迭代 5 |
| D9 | SSH 任意命令执行是否默认放开 | **不**——`SSH_ALLOW_ARBITRARY_COMMANDS` 默认 false，工作台语义操作不受限，任意命令需显式开启 | 迭代 5 安全边界 |
| D10 | SSH host key 策略：TOFU + 强制比对 vs 免校验 | TOFU（首次记录指纹，变更即拒绝 + 告警）；绝不静默接受新指纹 | 迭代 5 |
| D11 | 原型渲染：服务端截图 / 沙箱 dev server / 纯前端 sandboxed iframe | 纯前端 sandboxed iframe（无构建、无端口、无 Chromium 依赖；CSP + sandbox 双闸） | 迭代 6 |
| D12 | 原型代码的运行时能力面：纯静态 vs 允许 fetch mock | **纯静态 + postMessage 注入 mock 数据**（`connect-src 'none'` 硬封网络，平台数据永不进沙箱） | 迭代 6 安全边界 |
| D13 | 原型是否允许引入 CDN 依赖（React UMD 等） | **否**——零依赖 ES module（离线可渲染、供应链风险为零、bundle 尺寸可控） | 迭代 6 prompt 约束 |

## 四、风险

1. **Jenkins 联调环境**：实例地址已定（`http://182.92.151.228:8080/`，公网可达），但 API Token 与 job 命名约定未提供，迭代 3 前期全 mock；需用户提供 token 与 job 约定后实机联调；另注意该地址是 HTTP，`jenkins_client` 不得强制 HTTPS，且需走 `net_guard` 白名单语义（该 IP 属外部目标，有别于环境表内网目标）。
2. **PTY 并发与僵尸进程**：stale 终端清理必须进 lifespan 恢复逻辑（对齐 stale run 恢复的既有模式），否则重启后进程泄漏。
3. **大文件上传内存**：全部流式（tempfile + 分块 put），绝不整体读内存；预签名 URL 走 302 避免代理带宽。
4. **多租户下的 git 安全**：git 命令全部 `-C <工作区根>` + 字面路径（照搬 sidebar「paths stay literal」原则），无 shell 拼接。
5. **迁移纪律**：每个迭代独立迁移号（0011–0014），不回改历史迁移；启动时版本检查（现有机制）兜底。（迭代 6 除外——原型复用 artifacts 表，`type` 列为自由文本，无新迁移。）
6. **SSH 连接池的进程模型**：paramiko 连接与 channel 全走线程池（`to_thread`），必须压测并发上限（默认 executor 容量约 40 线程）；uvicorn 单 worker 部署下连接池在进程内，多 worker 部署需文档声明「每 worker 独立池」或用 `--workers 1` 收敛。
7. **沙箱渲染的纵深防御不能只靠一层**：sandbox iframe（opaque origin）+ CSP（connect-src none）+ 写入时静态校验三层必须同时存在——任何一层被浏览器实现差异绕过（如 Safari 对 srcDoc module 的支持差异），另两层仍兜底；validator 的降级路径保证坏包永不阻塞需求主流程。

## 五、里程碑排期（按单人全职估算）

| 周 | 内容 |
|---|---|
| W1 | 迭代 0 + 迭代 1（后端 + 前端 + 测试） |
| W2–W3 | 迭代 2（fs/git 后端 → 终端 → 前端工作台 → 测试） |
| W4 | 迭代 3（client + 状态机 + webhook + 前端，全 mock 验收）+ Jenkins 实机联调（需 D3 就绪） |
| W5 | 迭代 4 + 全链路冒烟回归（`smoke.py` 150+ 项不回退） |
| W6 | 迭代 5（SSH backend + 连接池 → 主机管理 → 远端工作台/终端 → 测试；前置：迭代 2 的 WorkspaceTransport 抽象） |
| W7 | 迭代 6（原型 Studio：生成端 prompt/validator → 拼接器/API → 前端渲染壳与 Web/App 切换 → 测试；独立无前置，若 W2–W4 有插空可提前） |

每个迭代收尾统一跑：`npm run lint` + 相关 `tests/*_flow.py` + `smoke.py`（后端已起时）。

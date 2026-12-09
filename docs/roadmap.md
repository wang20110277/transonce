# 迭代路线：DevOps 工作台（Jenkins CI/CD · 研发/测试工作台 · MinIO 制品）

> 2026-12-09 规划。目标：把「会议纪要 → 需求 → 原型/架构 → 任务 → 编码 → 测试 → 制品 → CI/CD → 部署 → 监控告警」链路中当前缺失的**真实执行层**补齐——CI/CD 接 Jenkins、研发/测试提供文件/Git/终端/本地文件工作台、制品落本地 MinIO 对象存储。
> 参考实现：`/Users/lindaw/Documents/devops/sidebar`（DSH-better-sidebar）的 file / git / terminal / upload 模块。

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
```

依赖关系：3 的制品归档依赖 1；4 的测试触发依赖 3；2 独立，可与 1 并行开工。

**外部环境（已确认，2026-12-09 探测均 200 可达）**：Jenkins `http://182.92.151.228:8080/`，GitLab `http://182.92.151.228/`（同一台服务器）；本地 MinIO `http://127.0.0.1:9000`（minioadmin / minioadmin123）。待补：Jenkins API Token、GitLab Access Token（连接已有机制，按租户配）、Jenkins job 内 clone 地址形式（同机内网还是公网回环）。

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

## 四、风险

1. **Jenkins 联调环境**：实例地址已定（`http://182.92.151.228:8080/`，公网可达），但 API Token 与 job 命名约定未提供，迭代 3 前期全 mock；需用户提供 token 与 job 约定后实机联调；另注意该地址是 HTTP，`jenkins_client` 不得强制 HTTPS，且需走 `net_guard` 白名单语义（该 IP 属外部目标，有别于环境表内网目标）。
2. **PTY 并发与僵尸进程**：stale 终端清理必须进 lifespan 恢复逻辑（对齐 stale run 恢复的既有模式），否则重启后进程泄漏。
3. **大文件上传内存**：全部流式（tempfile + 分块 put），绝不整体读内存；预签名 URL 走 302 避免代理带宽。
4. **多租户下的 git 安全**：git 命令全部 `-C <工作区根>` + 字面路径（照搬 sidebar「paths stay literal」原则），无 shell 拼接。
5. **迁移纪律**：每个迭代独立迁移号（0011–0013），不回改历史迁移；启动时版本检查（现有机制）兜底。

## 五、里程碑排期（按单人全职估算）

| 周 | 内容 |
|---|---|
| W1 | 迭代 0 + 迭代 1（后端 + 前端 + 测试） |
| W2–W3 | 迭代 2（fs/git 后端 → 终端 → 前端工作台 → 测试） |
| W4 | 迭代 3（client + 状态机 + webhook + 前端，全 mock 验收）+ Jenkins 实机联调（需 D3 就绪） |
| W5 | 迭代 4 + 全链路冒烟回归（`smoke.py` 150+ 项不回退） |

每个迭代收尾统一跑：`npm run lint` + 相关 `tests/*_flow.py` + `smoke.py`（后端已起时）。

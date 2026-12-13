# 本地模式工作台（三栏布局）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增独立的「本地工作台」全屏三栏形态——左栏（菜单 + 对话历史）、中栏（Agent 对话框）、右栏（Studio 工作台：文件树/编辑器/git 着色/**Stitch 式实时预览**），并提供「上传工作成果到远程制品仓」的桥；现有 DevOps 远程协作界面保持不变。实时确认渲染：中栏让 Agent 生成原型页 → 文件直接落工作区 `prototypes/` → 右栏 sandboxed iframe 即时渲染（每对话回合刷新，非流式）→ 口头迭代 → 满意后上传远程（迭代 6 渲染核心提前落地）。

**Architecture:** 「本地」= 平台服务器本机工作区（`data/workspaces/tenants/{tid}/{uid}`，与未来迭代 5 的 SSH 远端相对），Web 与桌面 Electron 共用同一前端。后端新增 `workspace_fs.py`（路径消毒 + 原子读写）→ `workspace_git.py`（porcelain v2 只读解析）→ `routers/workspace.py`（`/api/tenants/{tid}/workspace`）；发布桥复用迭代 1 的 MinIO `storage.put_stream` + `artifacts` 行，**无新表无迁移**。实时确认渲染走既有对话动作体系：`orchestration.py` 新增 `prototype` 意图（Agent 生成零依赖单页包 → 三重校验 → 落工作区 `prototypes/`），前端 `action_result` 驱动右栏 sandboxed iframe 预览自动刷新。前端把 `GlobalAIChat` 的对话逻辑抽成 `useChatSession` + `ChatPanel` 复用；新增 `LocalWorkbench` 全屏视图，通过 `lib/nav.ts`（自 App.tsx 抽出）挂入导航。

**Tech Stack:** 后端 Python 3.12 / FastAPI / psycopg2 dict 直连（无 ORM）；前端 Vite 6 + React 19 + TS + Tailwind 4、zustand（仅现状使用）；git 经 `subprocess` 字面参数调用。

**Spec:** `docs/roadmap.md` 迭代 2（前半：文件/编辑/git/布局；终端另立后续计划）+ 迭代 6 的渲染核心（sandbox iframe + Web/App 视口，提前落地）+ 本文件。

## Global Constraints

- 所有工作区路径锚定在会话工作区根内：拒绝绝对路径、`..`、空段、URL 编码分隔符；新建/改名用单段名校验（拒绝含 `/`、`\`、控制字符、`.`、`..`）；工作区根不可改名/删除（路线图 D7 红线）。
- git 命令一律 `-C <root>` + 字面参数列表（`list` argv，禁 `shell=True`），无 shell 插值。
- 文件写原子性：temp sibling + `os.replace`；读超过 256 KB 截断并标 `truncated: true`。
- 原型渲染沙箱（生成代码 ≠ 任意代码）：iframe `sandbox="allow-scripts"` 且**不带** `allow-same-origin`（opaque origin）；生成包上限——单文件 ≤ 256 KB、文件数 ≤ 40、总量 ≤ 512 KB，超限拒绝入库；预览数据只来自工作区文件，平台数据不进沙箱。
- 全部端点先 `load_tenant_context(user, tenant_id, permission)`；活动日志：删除/改名/发布记 `activity_events`，读/写不记（高频噪声）。
- 密钥纪律不变；本计划无新密钥面。
- 前端 2 空格、函数组件 + hooks、`@/` 别名、Tailwind；文案中文。
- 每个任务收尾跑 `npm run lint`（前端涉及时）与对应离线测试；提交信息 `<type>: <中文简述>`。
- 不提交 `data/`、`.env`、`logs/`、`dist/`、`node_modules/`。

## Review Focus

1. **路径逃逸**（`..`、绝对路径、`a//b` 空段、单段名含分隔符/控制字符、符号链接出根）→ 400 且不触根外文件。测试：Task 1 消毒全表（含 `os.path.realpath` 后仍须在根内）。
2. **根目录破坏**（对根改名/删除/把根当文件写覆盖目录）→ 400。测试：Task 1、Task 2。
3. **写中断原子性**（temp 残留、rename 前异常）→ 目标文件内容不变。测试：Task 1（模拟 rename 抛错后原文件完好、无 sibling 残留入库面）。
4. **大文件读**（>256 KB）→ 截断 + `truncated: true`，前端显示提示，不整体撑爆内存。测试：Task 1、Task 2。
5. **非 git 仓库 / git 不存在**（工作区未 init、PATH 无 git）→ `git-status` 返回 `{branch: null, entries: {}}` 而非 500。测试：Task 3。
6. **跨租户访问**（他租户 tid）→ `load_tenant_context` 403/404。测试：Task 2（离线 stand-in 校验调用链）、Task 16（冒烟）。
7. **生成内容失控/恶意**（超大文件、文件数爆炸、路径逃逸的 path、含外链 script 的 HTML）→ 尺寸/数量上限 400、路径消毒 400、外链在 iframe 沙箱内不可达平台（CSP `connect-src 'none'` 由渲染层叠加）。测试：Task 12（上限与消毒全表）。

---

### Task 1: `workspace_fs.py` 纯函数层（根/消毒/读写/条目操作）

**Files:**
- Create: `trans-once/workspace_fs.py`
- Test: `trans-once/tests/workspace_flow.py`（本任务先建骨架 + 消毒/读写用例）
- Modify: `.gitignore`（加 `trans-once/data/`）

**Interfaces:**
- Produces（后续任务按此签名调用）:
  ```python
  def workspace_root(tenant_id: str, user_id: str) -> Path          # {AGENT_WORKDIR 或 trans-once/data/workspaces}/tenants/{tid}/{uid}，惰性 mkdir -p + 幂等 git init（失败仅记日志不阻断）
  def resolve_in_root(root: Path, rel_path: str) -> Path            # 消毒：""→root；拒绝绝对路径/../空段/realpath 出根；ValueError
  def assert_single_segment(name: str) -> None                      # 新建/改名单段名；ValueError
  def list_dir(root: Path, rel_path: str = "") -> list[dict]        # [{name, type:"file"|"dir", size, modified(ISO)}]，按 名称排序（目录优先）
  def read_file(root: Path, rel_path: str, max_bytes: int = 262144) -> dict   # {content, size, truncated}
  def write_file_atomic(root: Path, rel_path: str, content: str) -> dict      # {size}；temp sibling + os.replace
  def create_entry(root: Path, parent: str, name: str, is_dir: bool) -> None  # 重名冲突 ValueError
  def rename_entry(root: Path, rel_path: str, new_name: str) -> None          # 根拒绝 ValueError
  def delete_entry(root: Path, rel_path: str) -> None                          # 根拒绝 ValueError；目录递归删
  ```

- [ ] **Step 1: 写失败测试**（`tests/workspace_flow.py`，stdlib 断言风格照 `storage_flow.py` 的 `check(name, cond, detail)` 计数模式，不依赖 pytest）：消毒全表（绝对路径 / `..` / `a//b` / `./a` / 空段 / 单段名含 `/`、`\`、`\x00`、`.`、`..` / 根改名删除拒绝）、`read_file` 截断边界（256 KB ± 1）、`write_file_atomic` 写后读回一致、rename 后旧名消失、symlink 指根外 → `resolve_in_root` ValueError。
- [ ] **Step 2: 运行确认失败** — `python3 trans-once/tests/workspace_flow.py`（模块不存在，ImportError / 全 FAIL）。
- [ ] **Step 3: 实现 `workspace_fs.py`**（所有函数如上签名；排序规则：目录优先再按名称 `locale` 无关排序；`modified` 用 `datetime.fromtimestamp(...).isoformat()`）。
- [ ] **Step 4: 运行测试通过** — 同命令，全部 `✓`。
- [ ] **Step 5: Commit** — `git add trans-once/workspace_fs.py trans-once/tests/workspace_flow.py .gitignore && git commit -m "feat: 工作区文件层——路径消毒/原子写/条目操作"`

---

### Task 2: `routers/workspace.py` 树与文件端点 + 权限点注册

**Files:**
- Create: `trans-once/routers/workspace.py`
- Modify: `trans-once/main.py`（`app.include_router(workspace.router)`）
- Modify: `trans-once/config.py`（PERMISSIONS 增菜单组 `{"id": "workspace", "label": "本地工作台", "group": "菜单"}`；敏感操作组 `workspace.read` / `workspace.write`；ROLE_PRESETS 的「产品负责人/研发工程师/测试工程师」补 `workspace`，「研发工程师」补 `workspace.read`+`workspace.write`）
- Test: `trans-once/tests/workspace_flow.py`（追加路由用例）

**Interfaces:**
- Consumes: Task 1 全部函数；`deps.load_tenant_context` / `deps.log_activity`；`db` 模块。
- Produces: `router = APIRouter(prefix="/api/tenants/{tenant_id}", tags=["workspace"])`，端点：
  ```python
  GET  /workspace/tree?path=        → {"path": str, "entries": Entry[]}          # perm workspace.read；自动 workspace_root 初始化
  GET  /workspace/file?path=        → {path, content, size, truncated}           # perm workspace.read
  PUT  /workspace/file              → {path, size}    body {path, content}       # perm workspace.write
  POST /workspace/entries           → {ok: true}      body {parentPath, name, type: "file"|"dir"}   # perm workspace.write
  POST /workspace/entries/rename    → {ok: true}      body {path, newName}       # perm workspace.write；log_activity "workspace.entry_renamed"
  DELETE /workspace/entries?path=   → {ok: true}                                 # perm workspace.write；log_activity "workspace.entry_deleted"
  ```
  ValueError → `HTTPException(400, 中文原因)`（消毒失败/根操作/重名）；目录路径当文件读 → 400。

- [ ] **Step 1: 写失败测试** — 用 `fastapi.testclient.TestClient` 挂 workspace 路由（照 `storage_flow.py` 的 db/deps monkeypatch stand-in 模式；stand-in 上下文带全部权限）：tree 空根、PUT→GET 回读一致、新建/改名/删除 round-trip、`path=../../etc` → 400、跨租户 tid → 403（stand-in 拦截）、无 `workspace.write` 权限的 ctx → 403。
- [ ] **Step 2: 运行确认失败** — `python3 trans-once/tests/workspace_flow.py`（路由 404）。
- [ ] **Step 3: 实现路由 + main.py 注册 + config.py 权限**（每个 handler：`get_current_user` → `load_tenant_context(..., perm)` → 调 Task 1 函数 → ValueError 转 400）。
- [ ] **Step 4: 运行测试通过 + 后端可起** — `python3 trans-once/tests/workspace_flow.py` 全 `✓`。
- [ ] **Step 5: Commit** — `git commit -m "feat: 工作区 API——树/读写/条目操作与权限点"`

---

### Task 3: `workspace_git.py` git 状态着色（porcelain v2 只读）

**Files:**
- Create: `trans-once/workspace_git.py`
- Modify: `trans-once/routers/workspace.py`（增 `GET /workspace/git-status`，perm `workspace.read`）
- Test: `trans-once/tests/workspace_flow.py`（追加）

**Interfaces:**
- Produces:
  ```python
  def git_status(root: Path) -> dict   # {"branch": str|None, "entries": {relpath: "staged"|"modified"|"untracked"}}
                                       # subprocess.run(["git","-C",str(root),"status","--porcelain=v2","-z","--branch"], ...)
                                       # 非 git 仓库 / FileNotFoundError(git) / 超时(5s) → {"branch": None, "entries": {}}
  def parse_porcelain_z(payload: bytes) -> dict   # 纯解析，独立可测
  ```
  端点响应同 `git_status` 返回；分支行 `# branch.head` 解析，detached 显示 `(detached)`。

- [ ] **Step 1: 写失败测试** — `tmp_path` 建 fixture 仓库（`git init` + 配 `user.email/name` + 提交 + 改动 + 暂存 + 新文件），断言 `parse_porcelain_z` 的 staged/modified/untracked 分类与 branch；空目录（非仓库）→ 空结果不抛错。
- [ ] **Step 2: 运行确认失败。**
- [ ] **Step 3: 实现**（`subprocess.run` argv 列表、`timeout=5`、`-z` NUL 分隔解析；`1 <XY>` 行取 X≠`.`→staged、Y≠`.`→modified 优先级 staged > modified，`? ` → untracked）。
- [ ] **Step 4: 运行测试通过。**
- [ ] **Step 5: Commit** — `git commit -m "feat: 工作区 git 状态——porcelain v2 只读解析与着色端点"`

---

### Task 4: 发布桥——工作区打包上传远程制品仓

**Files:**
- Create: `trans-once/workspace_publish.py`
- Modify: `trans-once/routers/workspace.py`（增 `POST /workspace/publish`，perm `artifact.upload`）
- Test: `trans-once/tests/workspace_flow.py`（追加）

**Interfaces:**
- Consumes: Task 1 `resolve_in_root`；`storage.put_stream`；`artifacts` 表列（沿用 0011：storage_key/size_bytes/content_type/uploaded_by/checksum）。
- Produces:
  ```python
  def publish_path(ctx, root: Path, rel_path: str, name: str | None, requirement_id: str | None) -> dict
  # zipfile 流式打包（目录→zip；单文件→直传原文），边读边算 SHA-256，累计超 config.MINIO_MAX_ARTIFACT_BYTES → ValueError("超出制品大小上限")
  # 对象键 tenants/{tid}/artifacts/{new_artifact_id}/{name}；插入 artifacts 行 type='workspace'，返回行（掩码风格同制品列表）
  ```
  路由：`log_activity(ctx, "workspace.published", {artifact_id, path, size})`；默认 `name = basename(path)-YYYYMMDD-HHmm.zip`。

- [ ] **Step 1: 写失败测试** — monkeypatch `storage.put_stream`（内存 dict stand-in，照 `storage_flow.py`）：目录发布 → artifact 行 `type='workspace'` + 对象键形状 + checksum 实算（本地重算 zip 比对）；超上限 → 400；消毒逃逸 path → 400。
- [ ] **Step 2: 运行确认失败。**
- [ ] **Step 3: 实现**（uuid 生成 artifact_id；`zipfile.ZipFile` 写入内存 `io.BytesIO` 分块累积，超限即中断抛错）。
- [ ] **Step 4: 运行测试通过。**
- [ ] **Step 5: Commit** — `git commit -m "feat: 工作区成果发布——打包上传 MinIO 制品仓"`

---

### Task 5: 前端类型与 API 客户端 workspace 节

**Files:**
- Modify: `trans-once-web-ui/src/types.ts`（文件尾追加）
- Modify: `trans-once-web-ui/src/services/api.ts`（增 `workspace` 节）

**Interfaces:**
- Consumes: Task 2–4 端点。
- Produces:
  ```ts
  export type WorkbenchEntry = { name: string; type: "file" | "dir"; size: number; modified: string };
  export type WorkbenchGitStatus = { branch: string | null; entries: Record<string, "staged" | "modified" | "untracked"> };
  export type WorkbenchFile = { path: string; content: string; size: number; truncated: boolean };
  // api.workspace：
  tree: (tid: string, path = "") => get<{ path: string; entries: WorkbenchEntry[] }>(`.../workspace/tree?path=${encodeURIComponent(path)}`)
  gitStatus: (tid: string) => get<WorkbenchGitStatus>(`.../workspace/git-status`)
  file: (tid: string, path: string) => get<WorkbenchFile>(`.../workspace/file?path=${encodeURIComponent(path)}`)
  saveFile: (tid: string, path: string, content: string) => put<{ path: string; size: number }>(`.../workspace/file`, { path, content })
  createEntry: (tid: string, parentPath: string, name: string, type: "file" | "dir") => post(`.../workspace/entries`, { parentPath, name, type })
  renameEntry: (tid: string, path: string, newName: string) => post(`.../workspace/entries/rename`, { path, newName })
  removeEntry: (tid: string, path: string) => del(`.../workspace/entries?path=${encodeURIComponent(path)}`)
  publish: (tid: string, path: string, name?: string, requirementId?: string) => post<Artifact>(`.../workspace/publish`, { path, name, requirementId })
  ```
  （若 api.ts 无 `put` 助手则仿 `post` 新增。）

- [ ] **Step 1: 实现类型与 API 方法**（纯声明层）。
- [ ] **Step 2: `npm run lint` 通过。**
- [ ] **Step 3: Commit** — `git commit -m "ui: 前端 workspace API 客户端与类型"`

---

### Task 6: `lib/nav.ts` 抽取 + 本地模式全屏入口

**Files:**
- Create: `trans-once-web-ui/src/lib/nav.ts`
- Modify: `trans-once-web-ui/src/App.tsx`

**Interfaces:**
- Produces:
  ```ts
  // lib/nav.ts —— 自 App.tsx 原样移出（内容不改），并新增：
  export type ViewId = ... | "local";
  // NAV「研发」组末尾增：{ id: "local", label: "本地工作台", icon: Monitor, perm: "workspace" }
  export const NAV, TITLES   // TITLES 增 local: "本地工作台"
  ```
  App.tsx：`view === "local"` 且 `allowed.has("local")` 时早返回 `<LocalWorkbench onExit={() => setView("dashboard")} onNavigate={(v) => setView(v)} />`（在租户门禁之后），不渲染远程外壳；`Monitor` 自 lucide-react 引入。

- [ ] **Step 1: 移出 NAV/TITLES/ViewId 到 `lib/nav.ts`，App.tsx 改 import；加 local 项与早返回**（`<LocalWorkbench>` 本任务先以最小占位组件同文件实现：三栏空壳 + 「返回平台」）。
- [ ] **Step 2: `npm run lint` 通过；`npm run dev` 手测：点「本地工作台」进入全屏、返回平台正常，其余视图不受影响。**
- [ ] **Step 3: Commit** — `git commit -m "ui: 导航模块化与本地工作台全屏入口"`

---

### Task 7: `lib/useChatSession.ts` 对话状态钩子（自 GlobalAIChat 抽取）

**Files:**
- Create: `trans-once-web-ui/src/lib/useChatSession.ts`
- Modify: `trans-once-web-ui/src/components/GlobalAIChat.tsx`

**Interfaces:**
- Produces:
  ```ts
  export type ChatSession = ReturnType<typeof useChatSession>;
  export function useChatSession(tid: string | null): {
    conversations: Conversation[]; activeId: string | null; messages: ChatMessage[];
    input: string; setInput(v: string): void; loading: boolean;
    context: Record<string, unknown> | null; setContext(c: Record<string, unknown> | null): void;
    error: string | null; agent: Agent | undefined;
    openConversation(c: Conversation): Promise<void>;   // 设 activeId + loadMessages(c.id, c.context)
    newConversation(): void;
    send(text?: string, ctx?: Record<string, unknown>, confirm?: boolean): Promise<void>;
    removeConversation(cid: string): Promise<void>;
    cancel(): void;                                     // activeId 存在时 api.chat.cancel
    refreshConversations(): Promise<void>;
  }
  ```
  逻辑原样搬移（含 tid 切换重置、发送后 `refreshWorkspace()`）；GlobalAIChat 内部改用该钩子，浮动行为与 `transonce:chat` 事件监听不变。

- [ ] **Step 1: 抽取钩子并重构 GlobalAIChat 调用之。**
- [ ] **Step 2: `npm run lint` 通过；手测浮动对话：新对话/发消息/历史切换/删除/确认执行均如常。**
- [ ] **Step 3: Commit** — `git commit -m "refactor: 对话状态抽为 useChatSession 钩子"`

---

### Task 8: `components/chat/ChatPanel.tsx` 对话面板组件（自 GlobalAIChat 抽取）

**Files:**
- Create: `trans-once-web-ui/src/components/chat/ChatPanel.tsx`
- Modify: `trans-once-web-ui/src/components/GlobalAIChat.tsx`

**Interfaces:**
- Consumes: Task 7 `ChatSession`。
- Produces: `export function ChatPanel({ session, className }: { session: ChatSession; className?: string })` —— 消息流（含 actionResult 确认/已执行条、loading 气泡、错误条、空态建议词）、输入区（Enter 发送/Shift+Enter 换行/停止生成按钮）、上下文附件条；高度自适应父容器（`flex flex-col min-h-0`）。GlobalAIChat 浮动壳内改渲染 `<ChatPanel session={...} />`，壳保留头部的最小化/关闭与历史下拉（下拉改为调 `session.openConversation`）。

- [ ] **Step 1: 抽取 ChatPanel；GlobalAIChat 瘦身为浮动壳 + 钩子。**
- [ ] **Step 2: `npm run lint` 通过；手测浮动对话全行为不变。**
- [ ] **Step 3: Commit** — `git commit -m "refactor: 抽出 ChatPanel 对话面板组件"`

---

### Task 9: `views/LocalWorkbench.tsx` 三栏骨架

**Files:**
- Create: `trans-once-web-ui/src/views/LocalWorkbench.tsx`
- Modify: `trans-once-web-ui/src/App.tsx`（Task 6 占位替换为真组件）

**Interfaces:**
- Consumes: `lib/nav.ts` 的 `NAV/ViewId`；Task 7/8。
- Produces: `export function LocalWorkbench({ onExit, onNavigate }: { onExit: () => void; onNavigate: (v: ViewId) => void })`
  布局 `fixed inset-0 z-40 flex bg-background`：
  - 左栏 `w-[264px] border-r flex flex-col`：顶 logo 行（Rocket 图标 + 「本地工作台」+ 返回平台按钮 `onExit`）→ NAV 分组按钮（点击 `onNavigate(id)` 退出并跳转；`local` 项高亮）→ 分隔线 → **对话历史**列表（`session.conversations`，项 = 标题 + 日期，激活高亮，点击 `session.openConversation`；底部「+ 新对话」）→ 用户信息行（复用 App 侧栏样式）。
  - 中栏 `w-[420px] border-r`：`<ChatPanel session={session} />`（session 由本组件 `useChatSession(tid)` 持有）。
  - 右栏 `flex-1 min-w-0`：Studio 工作台（Task 10–14 填充，本任务先占位「工作区加载中」骨架；最终结构 = 左侧 FileTree 子栏 + 右侧「编辑 / 预览」页签容器，页签状态由本组件持有）。
  - 窄屏（`< lg`）显示「请在桌面端使用本地工作台」提示。
  - `dark` 主题类沿用 `document.documentElement`（外层继承即可）。

- [ ] **Step 1: 实现三栏骨架（右栏占位）。**
- [ ] **Step 2: `npm run lint` 通过；手测：进入/退出、菜单跳转、历史切换与中栏对话联动。**
- [ ] **Step 3: Commit** — `git commit -m "ui: 本地工作台三栏骨架——菜单/对话历史/对话框"`

---

### Task 10: `components/workbench/FileTree.tsx` 懒加载树 + git 着色 + 条目操作

**Files:**
- Create: `trans-once-web-ui/src/components/workbench/FileTree.tsx`
- Modify: `trans-once-web-ui/src/views/LocalWorkbench.tsx`（右栏挂载）

**Interfaces:**
- Consumes: Task 5 `api.workspace`。
- Produces: `export function FileTree({ tid, activePath, onOpenFile }: { tid: string; activePath: string | null; onOpenFile: (path: string) => void })`
  - 状态：`entriesByDir: Record<string, WorkbenchEntry[]>`（展开即拉 `tree(path)`）、`expanded: Set<string>`、`gitStatus`（挂载 + 每次操作后刷新 `gitStatus(tid)`）、目录路径 = 相对根的 `/` 连接串。
  - 着色：`gitStatus.entries[相对路径]` → staged 绿 / modified 琥珀 / untracked 蓝 圆点；头部显示 `branch` Badge。
  - 行内操作（hover 显现 `…` 菜单）：新建文件 / 新建文件夹（行内输入行确认 `createEntry`）、重命名（行内输入行 `renameEntry`）、删除（`confirm()` + `removeEntry`）、**上传到远程**（Task 15 接线，本任务留按钮位）。目录操作后局部重拉该目录 tree；`.git` 目录不显示。
  - 根部工具行：刷新按钮（清 entriesByDir + gitStatus 重拉）。

- [ ] **Step 1: 实现组件并挂入右栏（左半 `w-[260px] border-r` 子栏）。**
- [ ] **Step 2: `npm run lint` 通过；手测：展开多级、着色随 git 状态变化、新建/改名/删除后树刷新。**
- [ ] **Step 3: Commit** — `git commit -m "ui: 工作台文件树——懒加载/git 着色/条目操作"`

---

### Task 11: `components/workbench/Editor.tsx` 查看与编辑

**Files:**
- Create: `trans-once-web-ui/src/components/workbench/Editor.tsx`
- Modify: `trans-once-web-ui/src/views/LocalWorkbench.tsx`（编辑器挂右栏右半，与 FileTree 同级联动 activePath）

**Interfaces:**
- Consumes: Task 5。
- Produces: `export function Editor({ tid, path, onClose }: { tid: string; path: string | null; onClose: () => void })`
  - `path` 变化即 `api.workspace.file` 拉取；`truncated` → 顶部琥珀提示「文件超过 256 KB，仅显示前 256 KB」并**禁用保存**。
  - `textarea`（等宽字体，`flex-1` 自适应）；dirty 跟踪（原始 content vs 输入）；`Cmd/Ctrl+S` 与保存按钮 → `saveFile` → 重置 dirty；文件名 + 关闭按钮；未选中文件显示空态。

- [ ] **Step 1: 实现组件并接线。**
- [ ] **Step 2: `npm run lint` 通过；手测：打开→改→保存→重开一致；截断文件禁保存。**
- [ ] **Step 3: Commit** — `git commit -m "ui: 工作台编辑器——查看/编辑/保存"`

---

### Task 12: 原型意图——Agent 生成单页包落工作区（后端）

**Files:**
- Modify: `trans-once/orchestration.py`（意图表 + `handle_chat` 分发新增 `prototype` 分支与处理函数）
- Test: `trans-once/tests/workspace_flow.py`（追加）

**Interfaces:**
- Consumes: Task 1 `workspace_fs`（`workspace_root` / `resolve_in_root` / `write_file_atomic`）；`agents.py` 既有生成通道（与 `design_requirement` 同层的调用方式，prompt 由本任务新增）。
- Produces:
  ```python
  # INTENTS 表新增 ("prototype", ("原型", "界面", "页面设计", "ui", "prototype"))
  def _handle_prototype(ctx, conversation, message: str, context: dict) -> dict
  # prompt 约束：输出 JSON {files: [{path, content}]}，零依赖单页（index.html + 相对路径 ES module，
  # 无 CDN/外链/fetch），Web 与 390px 手机视口自适应；目标目录 prototypes/<slug>/（slug 取自消息前 16 字符消毒）
  # 校验（任一不过 → 400 中文错误，不写盘）：files 非空、数量 ≤ 40、单文件 ≤ 256 KB、总量 ≤ 512 KB、
  #   每个经 resolve_in_root 锚定在 prototypes/<slug>/ 内
  # 写盘：逐文件 write_file_atomic（覆盖式迭代——同 slug 重写即「改一版」）
  # 返回 action_result = {"kind": "prototype", "dir": "prototypes/<slug>",
  #                       "previewPath": "prototypes/<slug>/index.html", "files": ["prototypes/<slug>/index.html", ...]}
  # log_activity(ctx, "workspace.prototype_generated", {dir, files: 数量})
  ```
  生成失败/Agent 不可用 → 文本回复说明，不抛 500（对齐既有 handler 容错风格）。

- [ ] **Step 1: 写失败测试** — monkeypatch agents 生成函数返回固定 files（含 index.html）：正常落盘 + action_result 形状；超单文件/超总量/超数量/路径逃逸（`../../x`、绝对路径）逐项 400 且盘上无残留；slug 消毒（消息含 `/`、空格时）；Agent 抛错 → 正常文本回复。
- [ ] **Step 2: 运行确认失败。**
- [ ] **Step 3: 实现**（意图注册 + handler；复用 `workspace_root(ctx.tenant["id"], ctx.user["id"])`）。
- [ ] **Step 4: 运行测试通过。**
- [ ] **Step 5: Commit** — `git commit -m "feat: 原型意图——Agent 生成单页包写入工作区"`

---

### Task 13: `components/workbench/Preview.tsx` 沙箱预览（Web/App 视口切换）

**Files:**
- Create: `trans-once-web-ui/src/components/workbench/Preview.tsx`
- Modify: `trans-once-web-ui/src/views/LocalWorkbench.tsx`（Studio 右侧页签容器挂「预览」页签）

**Interfaces:**
- Consumes: Task 5 `api.workspace.file`。
- Produces: `export function Preview({ tid, path, refreshKey }: { tid: string; path: string | null; refreshKey: number })`
  - `path` 或 `refreshKey` 变化 → `api.workspace.file(tid, path)` 拉 HTML → `<iframe sandbox="allow-scripts" srcDoc={content} className="w-full h-full" />`（**禁** `allow-same-origin`）；非 `.html` 文件显示「请选择 HTML 文件预览」空态。
  - 视口切换按钮组 `[桌面 | 手机]`：桌面 = 容器 `w-full`；手机 = 内容居中 `w-[390px] h-[844px]` 圆角壳（只改容器，iframe 不重载）。
  - 工具行：刷新按钮（refreshKey+1）、在新窗口打开（`blob:` URL，`sandbox` 属性同参）。

- [ ] **Step 1: 实现组件并挂入页签。**
- [ ] **Step 2: `npm run lint` 通过；手测：预览本地 HTML 可交互、手机/桌面切换不重载、DevTools 无对外网络请求。**
- [ ] **Step 3: Commit** — `git commit -m "ui: 工作台沙箱预览——Web/App 视口切换"`

---

### Task 14: 对话 × 预览联动（实时确认渲染闭环）

**Files:**
- Modify: `trans-once-web-ui/src/components/chat/ChatPanel.tsx`
- Modify: `trans-once-web-ui/src/views/LocalWorkbench.tsx`

**Interfaces:**
- Consumes: Task 12 `action_result.kind === "prototype"`；Task 13 `Preview`。
- Produces: `ChatPanel` 新增可选 prop `onActionResult?: (result: { kind: string } & Record<string, unknown>) => void`（在收到 assistant 消息后调用；`GlobalAIChat` 不传，行为不变）。`LocalWorkbench` 传入回调：kind 为 `prototype` 时 → `setPreviewPath(result.previewPath)` + 自动切到「预览」页签 + FileTree 目录缓存失效重拉（`refreshKey+1`）。

- [ ] **Step 1: 实现联动接线。**
- [ ] **Step 2: `npm run lint` 通过；手测（后端 + Agent 可用）：中栏「生成登录页原型」→ 右栏自动渲染；「按钮改蓝色」→ 预览刷新；远程浮动对话行为不变。**
- [ ] **Step 3: Commit** — `git commit -m "ui: 对话×预览联动——原型生成实时渲染"`

---

### Task 15: 「上传到远程」发布动作

**Files:**
- Modify: `trans-once-web-ui/src/components/workbench/FileTree.tsx`
- Modify: `trans-once-web-ui/src/views/LocalWorkbench.tsx`（承载确认弹层与结果提示）

**Interfaces:**
- Consumes: Task 4/5 `api.workspace.publish`；现有 ui Modal 风格。
- Produces: FileTree 目录/文件操作菜单的「上传到远程」→ Modal（预填 `name` 默认值 = `basename-YYYYMMDD-HHmm`，可改，说明文案「将打包上传到制品管理，供团队协作与流水线使用」）→ `publish` → 成功提示含制品名 → `refreshWorkspace()`（远程制品列表刷新）。

- [ ] **Step 1: 实现弹层与调用。**
- [ ] **Step 2: `npm run lint` 通过；手测（后端 + MinIO 已起）：发布目录 → 远程「制品管理」出现该制品、可下载。**
- [ ] **Step 3: Commit** — `git commit -m "ui: 工作台成果上传远程制品仓"`

---

### Task 16: 冒烟节 + 文档同步 + 全量回归

**Files:**
- Modify: `trans-once/tests/smoke.py`（新增「工作台」节，支持 `SMOKE_ONLY=workspace`）
- Modify: `TRANS.md`、`docs/roadmap.md`

**Interfaces:**
- Consumes: Task 2–4、Task 12 端点（以租户管理员身份，管理员具备全部权限）。

- [ ] **Step 1: smoke 新节**：登录管理员 → `tree` 根非空响应 → PUT 写 `hello.txt` → GET 回读一致 → 新建/改名/删除 round-trip → `git-status` 返回 `branch` 非空 → `publish` 小目录 → 制品列表出现 `type='workspace'` 行 → 删除该制品；原型节（Agent 可用时，否则 SKIP）：发「生成原型」消息 → `action_result.kind == "prototype"` → `file(previewPath)` 非空 HTML。沿用现有 smoke 的 check 输出与 SKIP 语义（后端未起时整节 SKIP）。
- [ ] **Step 2: 起后端跑 `python3 trans-once/tests/smoke.py`**（含新节全过、原 150+ 项不回退）；离线 `python3 trans-once/tests/workspace_flow.py` 全过；前端 `npm run lint` + `npm run build` 通过。
- [ ] **Step 3: 文档同步** — TRANS.md：Architecture 增 `workspace_fs.py / workspace_git.py / routers/workspace` 一句、Commands 测试清单加 `workspace_flow.py`、权限目录提及 workspace 组；roadmap.md 迭代 2 标注「2026-12-13 落地前半（布局/文件/编辑/git/发布/原型实时预览），终端与 Agent 工作区联动另立计划」、迭代 6 标注「渲染核心（sandbox iframe + Web/App 视口）已随本地工作台落地，Studio 视图与拼接器待续」。
- [ ] **Step 4: Commit** — `git commit -m "feat+docs: 工作台冒烟节与文档同步"`

---

## 非目标（明确不在本计划）

- 终端（PTY + WebSocket + xterm.js）——独立后续计划（迭代 2 后半）。
- CodeMirror、上传本地文件进工作区、打包下载、Electron「打开本地」——迭代 2.5。
- SSH 远端工作区——迭代 5。
- 打字机式流式渲染（逐 token 更新预览）——受当前请求/响应制对话 API 限制，本计划做到「每回合即时刷新」。
- 原型静态校验器全表（外链 import/eval 正则全检）、多模块拼接器、manifest 目录——迭代 6；本计划只做运行时沙箱 + 尺寸上限。
- 通用 Agent 命令直接落工作区（「人机同屏」终端联动）——迭代 4；本计划仅 `prototype` 意图经校验写盘。

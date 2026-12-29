# 工作台插件化（插件管理 + 安装制）— 设计

- **日期：** 2026-12-29（v3：默认空态 + 中栏默认展开 + Agent↔插件交互模型 §5.1；v2 修订 v1「编译期注册表」方案）
- **状态：** 设计稿（未实施）
- **范围：** 本地工作台右栏 Studio 区改为**插件槽位**——工作台是插件，在「插件管理」中安装/卸载/启停，**已安装且启用**的插件才在 Studio 区展示，多工作台手动切换。现有 Studio 迁出为首个内置插件「开发工作台」，后续以同一机制接入「游戏工作台」「视频工作台」。不改远程 DevOps 视图，不改后端进程托管语义。
- **硬性边界：左栏（项目/对话树）与中栏（Agent 对话）是宿主永久层，永不插件化、不随工作台切换变化**——插件制只作用于右栏 Studio 区（详见 §3.1）。

## 1. 现状与问题

**现状**（`LocalWorkbench.tsx` 895 行单文件）：

- 三栏布局：左栏项目/对话树 + 中栏 Agent 对话 + 右栏 Studio 工作台，全部硬编码在一个组件里。
- 右栏 Studio 内含：页签条（预览/编辑/差异/终端/SSH）、侧面板活动条（文件/Git/SSH）、6 个 keep-alive 页签区（Editor/DiffView/TerminalPanel/SshPanel/Preview/MobilePreview）、形态切换器（FormSwitcher：Web/Android/iOS）。
- 聊天动作分发（`onActionResult`）是 8 种 kind 的 if-else 链（prototype / prototypeExit / devserver / mobilepreview / file / delete / chat），直接操作 Studio 内部 state（tab/form/previewPath/activePath/refreshKey…）。
- 后端 `workspace_project.detect_project_type` 返回 `studioForm: web|android|ios`，只服务「形态」切换。

**问题：**

1. 「形态」（web/android/ios）是**预览面板级**概念，只切预览区；而游戏/视频工作台需要**完全不同的页签集、侧面板集与聊天动作**——现有 FormSwitcher 表达不了这个层级。
2. 新增一种工作台要改 LocalWorkbench 的 state、页签条、动作分发三处——违反开闭原则，895 行还会继续膨胀。
3. 聊天动作与工作台强耦合：`mobilepreview` 动作直接 set Studio 的 form/tab，游戏工作台出现后这套 if-else 无法扩展。
4. **（v2 新增）** 工作台全量可见：用户无法按需裁剪——游戏团队不需要视频工作台占着切换器；也没有统一的插件入口看「有哪些工作台、各自什么状态」。

**关键架构事实（对设计有利）：** 所有长生命周期进程（dev server、flutter run、PTY shell、SSH 会话）都活在**后端**，前端只是视图。因此插件安装/卸载/切换不会杀进程；keep-alive 只需保视图状态（iframe 应用状态、xterm 回放、帧缓存），与现有页签 keep-alive（hidden 切换）同一模式。

## 2. 目标与非目标

**目标：**

- 右栏变成「插件槽位」：宿主提供布局、折叠、左栏、对话、发布、目录选择等公共设施；工作台插件自包含页签/面板/动作。
- **插件管理**：统一入口浏览全部可用工作台插件（内置 + 后续扩展），安装/卸载/启用/停用，状态落库（租户级）。
- **安装制展示**：Studio 区只渲染「已安装且启用」的插件；未安装的在插件管理中显示「安装」按钮。
- **默认空态**：租户初始不装任何插件——Studio 区显示引导空态并自动收窄，中栏对话（默认展开）为主工作面；管理员在插件管理按需安装。
- **手动切换**：Studio 头部切换器只列已安装插件，点击即切；自动识别（项目类型）只做**建议**（提示可安装/可切换），不强制。
- **边界固定**：左栏/中栏永不插件化——无论装多少工作台、切到哪个，左栏项目/对话树与中栏 Agent 对话原样不动。
- 现有 Studio **零行为变化**迁出为 `dev` 插件（开发工作台）。
- 新增工作台 = 新增一个插件目录 + 注册表加一行，宿主与插件管理零改动。

**非目标（明确不做）：**

- **运行时动态加载第三方代码**（远程插件市场、热更新）——插件代码随前端构建打包，是**编译期注册**的可信代码；「安装」是**租户级启用**动作（落库），不是下载执行。安全面与 shadcn 组件同层。
- 插件间互相通信（v1 无场景）。
- 插件静默驱动 Agent——`askAgent` 只预填对话输入框，发送永远由用户确认（见 §5.1 通道三）。
- 每插件独立权限点（本地工作台本就登录即可用，见 config.py 权限目录注释）；插件管理入口仅管理员可见（见 §4.3）。
- 后端新增进程托管语义——工作台偏好与安装态只落库，进程仍由现有 workspace_* 模块管。

## 3. 核心概念与分层

```
┌─ LocalWorkbench（宿主）────────────────────────────────────┐
│ ★ 永久层（永不插件化，跨工作台共享）★                       │
│  左栏：项目/对话树        中栏：Agent 对话                   │
│ ┌────────────── 插件区（唯一可变层）───────────────────┐   │
│ │ 右栏 = WorkbenchSlot：                                │   │
│ │   头部：[工作台切换器(已安装)] [插件 headerExtras]    │   │
│ │   插件主体（keep-alive 挂载，仅已安装插件）           │   │
│ │   公共弹层：发布确认 / 目录选择 / 插件管理入口        │   │
│ └───────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────┘

插件（WorkbenchPlugin）自包含：
  dev    开发工作台   ← 现 Studio 整体（页签/侧面板/预览/编辑/终端/SSH）
  game   游戏工作台   ← 运行（WebGL/引擎 Play）/资源/场景/终端
  video  视频工作台   ← 播放器/素材库/时间线/终端

插件管理（PluginsView）：
  浏览注册表全部插件 → 已安装（启用/停用/卸载）/ 未安装（安装）
  默认态：无任何已安装插件 → Studio 区引导空态，中栏对话为主
```

**两层概念辨析：**

| 概念 | 层级 | 例子 | 状态存哪 |
|---|---|---|---|
| **工作台插件** | 右栏整体 | 开发/游戏/视频 | 安装态落库（租户级），激活态 localStorage（个人） |
| **形态** | 插件内部预览面板 | Web/Android/iOS | localStorage（个人），自动识别 + 手动覆盖 |

### 3.1 永久层与插件区（硬边界）

**左栏（项目/对话树）与中栏（Agent 对话）是永久层，永不插件化：**

- 组件归属宿主（`LocalWorkbench.tsx` 保留），不进 `plugins/`，不实现 `WorkbenchPlugin`，不受安装/卸载/启停影响。
- **对话连续性**：切换 dev ↔ game ↔ video 工作台时，左栏与中栏**不重渲染、不重挂载**——当前对话、消息流、Agent 会话状态、项目树展开态原样保留。React 层面：左/中栏是宿主的稳定 JSX 子树，插件区状态变化不触及它们的 props，天然不重渲染。
- **聊天是常量，工作台是可换的消费者**：`useChatSession` 与 ChatPanel 留在宿主；聊天动作（actionResult）由宿主广播给当前激活插件消费。Agent 说「启动并预览」时，哪个工作台激活就由哪个响应——对话语义不随插件增删变化。
- **目录选择器是永久层的延伸**：对话绑定的工作目录（workdir）属于会话而非工作台，切工作台不重选目录；插件经 `ctx.workdir` 只读消费。
- **中栏默认展开**：`chatCollapsed` 默认 false（现状保持，写死为设计保证）——对话是本地工作台的第一工作面；无插件时插件区自动收窄，宽度让给中栏。

### 3.2 职责边界

| 设施 | 归属 | 说明 |
|---|---|---|
| 三栏布局、折叠状态、窄屏守卫 | 宿主 | 现有逻辑不动 |
| 项目/对话树、ChatPanel、useChatSession | 宿主（**永久层**） | 聊天动作改为广播；跨工作台共享同一会话，永不插件化 |
| 发布到制品仓（publish 弹层）、目录选择器 | 宿主 | 插件经 `ctx.emit` 触发 |
| 文件树刷新信号（refreshKey） | 宿主广播 | Agent 落盘后 +1，插件自行消费 |
| 页签条 UI、keep-alive 容器、侧面板壳 | 共享 kit（`kit.tsx`） | 从现 Studio 抽出，插件按需组合 |
| 页签集、侧面板集、预览、聊天动作消费 | 插件 | 完全自包含 |
| **插件安装态（租户级）** | **后端表 + API** | 见 §4 |
| **插件激活态（个人级）** | localStorage | 记住上次用的工作台 |

## 4. 插件安装态（后端）

### 4.1 表（迁移 0016）

```sql
CREATE TABLE workbench_plugins (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    plugin_id TEXT NOT NULL,              -- "dev" | "game" | "video"（对应前端注册表 id）
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    installed_by UUID REFERENCES users(id) ON DELETE SET NULL,
    installed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, plugin_id)
);
CREATE INDEX idx_workbench_plugins_tenant ON workbench_plugins (tenant_id);
```

- **默认不装**：迁移只建表，**不种子任何插件**——新租户与存量租户初始安装态为空，Studio 区显示引导空态（§5），由管理员在插件管理按需安装。默认空是明确产品决策：工作台是可选能力，对话（永久层）才是默认工作面。
- **卸载语义**：删行。`dev` 标记内置（`builtin`），**安装后不可卸载**（API 拒绝）只能停用——防止误删唯一基础工作台；但默认不装，首次安装是显式动作。
- 偏好粒度：**租户级**（管理员装，全员可见）——与「租户级 RBAC」「集成配置租户级落库」同一口径；个人激活态另存 localStorage。

### 4.2 API（挂 `routers/workspace.py`，前缀 `/api/tenants/{tid}`）

| 端点 | 权限 | 语义 |
|---|---|---|
| `GET /workspace/plugins` | 登录成员 | 列表 = 注册表元数据（id/label/icon 名/描述/内置标记）LEFT JOIN 安装态（enabled/installedAt/installedBy）。未安装的返回 `installed: false` |
| `POST /workspace/plugins/{plugin_id}/install` | `role.manage` | 插入行（幂等：已装则 no-op 返回现状）。校验 plugin_id 在注册表白名单内 |
| `POST /workspace/plugins/{plugin_id}/uninstall` | `role.manage` | 删行；`dev` 拒绝（400「内置插件不可卸载」）。卸载不删数据（无插件数据，仅偏好行） |
| `POST /workspace/plugins/{plugin_id}/enable` / `disable` | `role.manage` | 翻转 enabled |
| `GET /workspace/plugins/installed` | 登录成员 | 轻量端点：仅返回已安装且启用的 plugin_id 列表（Studio 区启动时拉，决定渲染哪些插件） |

- 权限选 `role.manage`（角色权限管理）而非新增 `plugin.manage`：插件安装是租户级配置动作，与角色/权限管理同层；避免权限目录膨胀。若后续要独立权限点，加 `plugin.manage` 一行即可（config.py PERMISSIONS 追加）。
- 审计：install/uninstall/enable/disable 写 `activity_events`（`log_activity`，与集成配置同一模式）。

### 4.3 前端「插件管理」入口

- **远程 DevOps 外壳**：`nav.ts` 加 `plugins` 视图（`integrations` 组内，label「插件管理」，perm `role.manage`）→ `views/PluginsView.tsx`。
- **本地工作台**：Studio 头部加「插件」图标按钮（Puzzle 图标）→ 打开插件管理弹层（复用同一组件，Modal 形态）——工作台内切换插件不必跳回远程外壳。
- **空态引导**：Studio 区无已安装插件时显示引导空态（「尚未安装工作台插件」+「安装工作台」按钮）——管理员点击直达插件管理；普通成员看到「联系管理员安装」提示。不做后端懒补齐（默认空是产品决策，见 §4.1）。

## 5. 插件契约（前端）

```ts
// src/components/workbench/host/types.ts
import type { ComponentType } from "react";

/** 宿主 → 插件的上下文（每次渲染传入，插件不持有宿主 state）。 */
export interface WorkbenchContext {
  tid: string;
  /** 对话工作目录（本机绝对路径），null = 工作区根。 */
  workdir: string | null;
  /** 本插件是否为当前激活工作台（false = keep-alive 隐藏）。 */
  active: boolean;
  /** 文件树刷新信号：Agent 落盘/发布后 +1。 */
  refreshKey: number;
  /** 插件 → 宿主事件（宿主据 kind 分发）。 */
  emit: (event: WorkbenchEvent) => void;
}

export type WorkbenchEvent =
  | { kind: "toast"; message: string }
  | { kind: "publish"; path: string; isDir: boolean }
  | { kind: "pickWorkdir" }
  | { kind: "openPluginManager" }
  | { kind: "askAgent"; prompt: string };   // 插件 → 宿主 → ChatPanel 预填（§5.1 通道三）

/** 聊天动作（ChatPanel onActionResult 的原样透传）。 */
export type ChatAction = { kind: string } & Record<string, unknown>;

/** 注册表元数据（编译期，随构建打包）。 */
export interface WorkbenchPluginMeta {
  id: string;                       // "dev" | "game" | "video"
  label: string;                    // 开发工作台
  description: string;              // 插件管理列表展示
  icon: ComponentType;
  builtin?: boolean;                // 内置插件不可卸载（dev = true）
  /** 项目识别结果 → 是否建议本工作台（仅作安装/切换建议，不强制）。 */
  suggestFor?: (project: ProjectTypeInfo) => boolean;
}

/** 完整插件 = 元数据 + 组件（组件 import 即打包，安装只是租户级启用）。 */
export interface WorkbenchPlugin extends WorkbenchPluginMeta {
  /** 插件主体。宿主常驻挂载（激活过的插件 hidden 不卸载）。 */
  component: ComponentType<{ ctx: WorkbenchContext }>;
  /** 头部附加控件（如 dev 的 FormSwitcher）。 */
  headerExtras?: ComponentType<{ ctx: WorkbenchContext }>;
  /** 聊天动作消费：返回 true = 已处理（宿主停止广播）。激活插件先收到。 */
  handleChatAction?: (action: ChatAction, ctx: WorkbenchContext) => boolean;
}
```

```ts
// src/components/workbench/host/registry.ts
import { DevWorkbench } from "../plugins/dev/DevWorkbench";
// import { GameWorkbench } from "../plugins/game/GameWorkbench";  // 后续

/** 编译期注册表：全部可用插件（代码随构建打包）。安装态由后端表决定展示。 */
export const WORKBENCH_PLUGINS: WorkbenchPlugin[] = [
  DevWorkbench,
  // GameWorkbench, VideoWorkbench,
];
export const BUILTIN_PLUGIN_IDS = ["dev"];
```

**安装制渲染流程：**

```
Studio 区挂载
  → GET /workspace/plugins/installed → []（默认空）| ["dev", ...]
  → registry.filter(p => installedIds.includes(p.id))   ← 只挂已安装插件
  → 空列表 → 插件区渲染引导空态 + 自动收窄，中栏对话占满剩余宽度
  → 非空 → 头部切换器渲染已安装插件（单项时退化为标题，不显切换器）
  → 激活插件 = localStorage("transonce.localworkbench.plugin")
             ∩ 已安装列表（卸载/停用后回落到第一个已安装插件）
```

**手动切换**：切换器点击即切（写 localStorage）；**自动识别降级为建议**——workdir 变化时宿主调 `projectType`，若识别出的 workbench 未安装，切换器旁显示「检测到游戏项目 · 安装游戏工作台」提示（点击跳插件管理），已安装则提示「切换到 X 工作台」（点击即切，不自动切）。理由：安装制下「自动切到未安装插件」是死路，建议式交互保持手感又不越权。

### 5.1 Agent ↔ 插件交互模型（自动化编辑与更新同步）

**核心原则：Agent 与插件不直接对话，以后端状态为汇合点。** Agent（ACP 子进程）只做三件事——写磁盘、起进程、产出 actionResult；插件只做一件事——读后端状态渲染视图。两边永不互相调用，宿主是唯一的接线员。

```
                    ┌─────────────── 后端（事实源）───────────────┐
                    │  磁盘文件 / dev server / flutter run / PTY   │
                    └──────┬──────────────────────────▲────────────┘
                           │ actionResult              │ REST/SSE
   通道一（下行）           │（随聊天回合返回）          │（插件自己拉）
   Agent ──▶ ChatPanel ──▶ 宿主广播 ──▶ 插件消费          插件视图
   通道二（状态同步）        │                           ▲
   磁盘变化 ──▶ refreshKey ─┘                           │
   通道三（上行）                                        │
   插件 ──emit(askAgent)──▶ 宿主 ──▶ ChatPanel 预填 ◀───┘ 用户确认发送
```

**通道一：聊天动作下行（Agent → 插件，指令式）**

Agent 完成一回合后，`actionResult` 随消息返回，宿主广播给激活插件（分发协议见 §6）。这是**自动化编辑**的主路径：

| actionResult kind | 语义 | dev 插件消费（现状） | 未来插件消费示例 |
|---|---|---|---|
| `file` | Agent 写了文件 | 刷新文件树 + 打开编辑器/预览 | game：刷新资源树；video：刷新素材库 |
| `chat.changedFiles` | Agent 改了 N 个文件 | 刷新 + Editor 重载 | 同上 |
| `delete` | Agent 删了文件 | 关编辑/预览 + 刷新 | game：卸载场景引用 |
| `prototype` | 生成了原型包 | 切预览页签渲染 | — |
| `devserver` / `mobilepreview` | 起了预览进程 | 切预览 + 拉运行状态 | game：`gamerun` 切运行页签 |
| `gitcommit` | 提交推送完成 | Git 面板刷新 | 同左（kit 共享） |

**通道二：状态同步（后端 → 插件，拉取式）**——「更新同步」的关键：

- **refreshKey 广播**：Agent 落盘（file/delete/chat/prototypeExit）后宿主 +1，插件自行决定消费什么（文件树重拉、编辑器重载、资源索引重建）。这是**粗粒度**信号——不传内容只传「变了」。
- **细粒度同步靠既有后端协议**，插件按需选用：
  - 文件内容：`GET /workspace/file`（Editor 打开/重载时拉）
  - Git 状态：`GET /workspace/git-status`（GitPanel 轮询/refreshKey 触发）
  - dev server / 移动预览：`GET /workspace/dev/status`、`/workspace/mobile/status`（Preview/MobilePreview 轮询）
  - 终端/SSH 输出：`/workspace/terminals/{sid}/frames` 长轮询（帧式协议，断线重接快照回放）
- **为什么不用 WebSocket 推送**：现有链路全是「后端持有进程 + 前端轮询/长轮询」，插件沿用同一模式即可获得秒级同步；引入推送总线是独立演进（roadmap 已列），不与插件化绑定。

**自动化编辑闭环示例**（用户在对话说「把首页标题改成 XX 并跑起来」）：

```
1. Agent（ACP）改 index.html / 起 dev server        ← 后端磁盘与进程变化
2. actionResult {kind:"chat", changedFiles:[...]}    ← 通道一
   + {kind:"devserver"} 
3. 宿主广播 → dev 插件：refreshKey+1（文件树/Git 刷新）
   + 切预览页签 + Preview 拉 /dev/status（starting→running）
4. Preview iframe 加载 → 用户看到新标题              ← 通道二完成同步
```

**通道三：插件上行（插件 → Agent，建议式）**

插件经 `ctx.emit({kind:"askAgent", prompt})` 把上下文递给宿主，宿主调 ChatPanel **预填输入框**（复用现有 `askAgent` 事件机制，store.ts 已有），**发送由用户确认**——插件永不静默驱动 Agent。典型场景：game 插件资源面板选中贴图 → 「让 Agent 优化这张贴图」预填；video 插件时间线选中片段 → 「让 Agent 剪掉这段」预填。

**兜底**：激活插件未消费且无其他已安装插件消费的 action kind，宿主 toast「当前工作台不支持该动作」——不静默丢弃（默认空态下所有动作都走这条兜底，对话本身不受影响）。

## 6. 目录结构与迁移映射

```
src/components/workbench/
  host/
    types.ts            # §5 契约
    registry.ts         # 编译期注册表
    WorkbenchSwitcher.tsx  # 工作台切换器（已安装插件分段控件）
    kit.tsx             # TabStrip / KeepAliveSection / SidePanelShell（从现 Studio 抽出）
  plugins/
    dev/
      DevWorkbench.tsx  # 现 LocalWorkbench 右栏整体迁入
      chatActions.ts    # dev 插件的 handleChatAction（8 种 kind 迁入此处）
    game/               # 后续：GameWorkbench.tsx
    video/              # 后续：VideoWorkbench.tsx
src/views/PluginsView.tsx          # 远程外壳的插件管理页
src/components/workbench/host/PluginManagerModal.tsx  # 本地工作台内的插件管理弹层
```

**现 LocalWorkbench state 迁移映射：**

| 现 state / 逻辑 | 去向 |
|---|---|
| `tab`（editor/preview/diff/terminal/ssh） | dev 插件内部 |
| `form` + FormSwitcher | dev 插件内部（形态是插件概念） |
| `sidePanel`（files/git/ssh）+ 折叠 | dev 插件内部 |
| `activePath` / `previewPath` / `diffTarget` / `fileHistoryRequest` | dev 插件内部 |
| `devActivateKey` / `mobileActivateKey` / `editorReloadKey` | dev 插件内部 |
| `sidebarCollapsed` / `chatCollapsed` / `studioCollapsed` | 宿主（studioCollapsed 改名 pluginCollapsed，语义=折叠整个插件槽位） |
| `publish` / `doPublish` / `dirPicker` / toast | 宿主（插件经 emit 触发） |
| `projects` / `grouped` / `projectForm` | 宿主（左栏不动） |
| `onActionResult` if-else 链 | 宿主广播 → `dev/chatActions.ts` 消费 |
| `refreshKey` | 宿主持有并广播（Agent 落盘是全局事实） |

**聊天动作分发协议：** 宿主收到 `actionResult` 后按序广播——当前激活插件先试 `handleChatAction`，返回 true 即止；否则按注册表顺序试其余**已挂载**插件；都没消费则 toast 兑底（§5.1）。dev 插件接管全部现有 8 种 kind（行为不变）；game 插件未来消费自己的 `gamerun` 等 kind。`refreshKey` 广播不属动作分发——任何插件落盘都该让文件树刷新，宿主直接对 `file`/`delete`/`chat`/`prototypeExit` kind +1（与现状一致）。

**兜底规则**：若激活插件未消费且没有其他已安装插件消费（如 dev 被停用后聊天说「保存为」），宿主显示 toast「当前工作台不支持该动作」——不静默丢弃。

## 7. keep-alive 策略

- **页签级**（插件内部）：沿用现状——常驻 + hidden 切换，Editor/DiffView/TerminalPanel/SshPanel/Preview/MobilePreview 全保留。
- **插件级**（宿主）：**激活过的已安装插件常驻挂载**（hidden 切换），未激活过的从不挂载；**卸载/停用后立即卸载组件**（进程在后端不受影响，重装后视图重建）。理由：Preview iframe 重挂丢 Web 应用运行态、MobilePreview 帧缓存清空——与页签 keep-alive 同一权衡。工作台数量 ≤3，内存可接受。
- `studioCollapsed`（右栏折叠成窄条）语义平移为「折叠当前插件槽位」，折叠不卸载。

## 8. 后续工作台蓝图（验证契约够用）

**游戏工作台（game）：**
- 页签：运行（WebGL 预览 iframe / 引擎 Play 视口）、资源（assets 树，复用 FileTree 传不同根）、场景、终端。
- 复用宿主 kit：TabStrip、SidePanelShell、文件树、Git、终端、SSH、发布。
- 聊天：「运行游戏」→ 后端 `gamerun` 意图 → game 插件 `handleChatAction` 切运行页签。
- `suggestFor`：projectType.workbench === "game"。

**视频工作台（video）：**
- 页签：播放器（渲染输出预览）、素材库、时间线、终端。
- 素材库 = FileTree 过滤视频扩展名；时间线为插件自研组件。
- 同样只写一个插件文件 + registry 一行 + 插件管理里点「安装」。

两者都不需要改宿主、契约或后端进程托管——这就是本次抽取的验收标准。

## 9. 实施步骤（每步可独立验证）

1. **抽 kit**：从 LocalWorkbench 右栏抽出 TabStrip/KeepAliveSection/SidePanelShell 到 `host/kit.tsx`（纯搬移，LocalWorkbench 改为引用）。
2. **立契约**：写 `host/types.ts` + `host/registry.ts`（只注册 dev 占位）。
3. **迁插件**：右栏整体（含 §6 表中全部 state）迁入 `plugins/dev/DevWorkbench.tsx`；`chatActions.ts` 接管 8 种 kind；宿主右栏换成 `<WorkbenchSlot>`（切换器 + 已安装插件挂载 + 广播）。
4. **后端安装态**：迁移 0016 建 `workbench_plugins` 表（不种子，默认空）；`routers/workspace.py` 加 5 个端点（§4.2）；`detect_project_type` 加 `workbench` 字段（godot/unity/unreal → game）。
5. **插件管理 UI**：`PluginsView.tsx`（远程外壳）+ `PluginManagerModal.tsx`（工作台内弹层）——列表/安装/卸载/启停，内置插件隐藏卸载按钮。
6. **接安装制**：Studio 区拉 `plugins/installed` 过滤注册表；切换器只列已安装；自动识别降级为建议提示；卸载回落逻辑。
7. **回归**：`npm run lint`；`alembic upgrade head`；`SMOKE_ONLY=workspace`（工作台节含 SSH/移动）+ smoke 加插件管理节（安装/卸载/启停/内置不可卸载/未安装不渲染）；手工验证——聊天「生成原型/启动并预览/提交并推送」三条链路行为与重构前一致、卸载 dev 后聊天动作有兜底 toast、折叠状态持久化。

预计宿主从 895 行降到 ~450 行（左栏 + 对话 + 槽位 + 弹层），dev 插件 ~500 行自包含，PluginsView ~200 行。

## 10. 验收

- [ ] 插件管理（远程外壳页 + 工作台弹层）列出全部注册插件，安装/卸载/启停即时生效并写审计。
- [ ] 未安装插件不出现在 Studio 切换器，也不挂载组件；安装后立即可切。
- [ ] `dev` 安装后不可卸载（API 400 + UI 隐藏按钮），可停用（停用后 Studio 回落到空态提示「去插件管理启用」）。
- [ ] 新租户/存量租户初始安装态为空：Studio 区显示引导空态、插件区自动收窄、中栏对话默认展开占主宽度；聊天动作走兑底 toast，对话功能不受影响。
- [ ] 新增一个空壳插件（如 `game`，仅一个页签占位）+ registry 一行，即出现在插件管理列表，安装后出现在切换器，宿主零改动。
- [ ] dev 插件行为与现状逐项一致：页签 keep-alive、聊天动作、形态自动识别、折叠持久化。
- [ ] `detect_project_type` 对 godot/unity 目录返回 `workbench: "game"`，前端显示「安装游戏工作台」建议（未装）或「切换」提示（已装）。
- [ ] lint 通过；迁移可升级可回滚；`SMOKE_ONLY=workspace` 全绿。

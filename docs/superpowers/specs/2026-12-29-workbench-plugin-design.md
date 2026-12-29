# 工作台插件化（Studio 作为第一个插件）— 设计

- **日期：** 2026-12-29
- **状态：** 设计稿（未实施）
- **范围：** 把本地工作台右栏的 Studio 工作台整体抽成「工作台插件」，宿主（LocalWorkbench）只保留公共设施；现有 Studio 迁出为第一个插件「开发工作台」，后续以同一种契约接入「游戏工作台」「视频工作台」。不改远程 DevOps 视图，不改后端进程托管语义。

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

**关键架构事实（对设计有利）：** 所有长生命周期进程（dev server、flutter run、PTY shell、SSH 会话）都活在**后端**，前端只是视图。因此插件切换/卸载不会杀进程；keep-alive 只需保视图状态（iframe 应用状态、xterm 回放、帧缓存），与现有页签 keep-alive（hidden 切换）同一模式。

## 2. 目标与非目标

**目标：**

- 右栏变成「插件槽位」：宿主提供布局、折叠、左栏、对话、发布、目录选择等公共设施；工作台插件自包含页签/面板/动作。
- 现有 Studio **零行为变化**迁出为 `dev` 插件（开发工作台）。
- 新增工作台 = 新增一个插件目录 + 注册表加一行，宿主零改动。
- 两层切换：**工作台**（插件级：开发/游戏/视频）× **形态**（插件内部：Web/Android/iOS），各自独立自动识别 + 手动覆盖。

**非目标（明确不做）：**

- 运行时动态加载第三方插件（安全面无需求、复杂度高）——插件是**编译期注册**（registry 数组），与 shadcn 组件同层可信。
- 插件间互相通信（v1 无场景）。
- 每插件独立权限点（本地工作台本就登录即可用，见 config.py 权限目录注释）。
- 后端新增表/迁移——工作台偏好沿用 localStorage（与现有 form/sidebar 折叠状态同一模式）。

## 3. 核心概念与分层

```
┌─ LocalWorkbench（宿主）────────────────────────────────────┐
│ 左栏：项目/对话树        中栏：Agent 对话                    │
│ 右栏 = WorkbenchSlot：                                      │
│   ┌─ 头部：[工作台切换器] [插件 headerExtras] [页签条?] ──┐  │
│   ├─ 插件主体（keep-alive 挂载）                           │  │
│   └─ 公共弹层：发布确认 / 目录选择（宿主级）                │  │
└─────────────────────────────────────────────────────────────┘

插件（WorkbenchPlugin）自包含：
  dev    开发工作台   ← 现 Studio 整体（页签/侧面板/预览/编辑/终端/SSH）
  game   游戏工作台   ← 运行（WebGL/引擎 Play）/资源/场景/终端
  video  视频工作台   ← 播放器/素材库/时间线/终端
```

**职责边界：**

| 设施 | 归属 | 说明 |
|---|---|---|
| 三栏布局、折叠状态、窄屏守卫 | 宿主 | 现有逻辑不动 |
| 项目/对话树、ChatPanel、useChatSession | 宿主 | 聊天动作改为广播 |
| 发布到制品仓（publish 弹层）、目录选择器 | 宿主 | 插件经 `ctx.emit` 触发 |
| 文件树刷新信号（refreshKey） | 宿主广播 | Agent 落盘后 +1，插件自行消费 |
| 页签条 UI、keep-alive 容器、侧面板壳 | 共享 kit（`kit.tsx`） | 从现 Studio 抽出，插件按需组合 |
| 页签集、侧面板集、预览、聊天动作消费 | 插件 | 完全自包含 |

## 4. 插件契约

```ts
// src/components/workbench/host/types.ts
import type { ComponentType, ReactNode } from "react";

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
  | { kind: "pickWorkdir" };

/** 聊天动作（ChatPanel onActionResult 的原样透传）。 */
export type ChatAction = { kind: string } & Record<string, unknown>;

export interface WorkbenchPlugin {
  /** 唯一 id，同时是 localStorage 偏好键后缀。 */
  id: string;                       // "dev" | "game" | "video"
  label: string;                    // 开发工作台
  icon: ComponentType;
  /** 项目识别结果 → 是否建议本工作台（自动切换用；缺省 false）。 */
  suggestFor?: (project: ProjectTypeInfo) => boolean;
  /** 头部附加控件（如 dev 的 FormSwitcher）。keep-alive 语义由宿主保证。 */
  headerExtras?: ComponentType<{ ctx: WorkbenchContext }>;
  /** 插件主体。宿主常驻挂载（激活过的插件 hidden 不卸载）。 */
  component: ComponentType<{ ctx: WorkbenchContext }>;
  /** 聊天动作消费：返回 true = 已处理（宿主停止广播）。激活插件先收到。 */
  handleChatAction?: (action: ChatAction, ctx: WorkbenchContext) => boolean;
}
```

```ts
// src/components/workbench/host/registry.ts
import { DevWorkbench } from "../plugins/dev/DevWorkbench";
// import { GameWorkbench } from "../plugins/game/GameWorkbench";  // 后续

export const WORKBENCH_PLUGINS: WorkbenchPlugin[] = [
  DevWorkbench,
  // GameWorkbench, VideoWorkbench,
];
export const DEFAULT_PLUGIN_ID = "dev";
```

**自动切换手感**（与现有 FormSwitcher 完全同构）：宿主在 workdir 变化时调 `api.workspace.projectType`，取返回的 `workbench` 字段（见 §6）遍历 `suggestFor`；命中且用户未手动覆盖 → 自动切；手动选择写 `localStorage("transonce.localworkbench.plugin")`；workdir 切换重置 manual 标记。

## 5. 目录结构与迁移映射

```
src/components/workbench/
  host/
    types.ts            # §4 契约
    registry.ts         # 插件注册表
    WorkbenchSwitcher.tsx  # 工作台切换器（分段控件，替代现「Monitor + Studio 工作台」标题）
    kit.tsx             # TabStrip / KeepAliveSection / SidePanelShell（从现 Studio 抽出）
  plugins/
    dev/
      DevWorkbench.tsx  # 现 LocalWorkbench 右栏整体迁入
      chatActions.ts    # dev 插件的 handleChatAction（8 种 kind 迁入此处）
    game/               # 后续：GameWorkbench.tsx
    video/              # 后续：VideoWorkbench.tsx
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

**聊天动作分发协议：** 宿主收到 `actionResult` 后按序广播——当前激活插件先试 `handleChatAction`，返回 true 即止；否则按注册表顺序试其余**已挂载**插件；都没消费则忽略。dev 插件接管全部现有 8 种 kind（行为不变）；game 插件未来消费自己的 `gamerun` 等 kind。`refreshKey` 广播不属动作分发——任何插件落盘都该让文件树刷新，宿主直接对 `file`/`delete`/`chat`/`prototypeExit` kind +1（与现状一致）。

## 6. 后端配套（最小改动）

**`workspace_project.detect_project_type` 增加 `workbench` 字段**（纯函数，判定顺序在现有 form 判定之后追加）：

| 判定 | 证据 | workbench |
|---|---|---|
| Godot | `project.godot` | game |
| Unity | `ProjectSettings/ProjectVersion.txt` + `Assets/` | game |
| Unreal | `*.uproject` | game |
| 其余（web/flutter/android/ios/rn） | 现有规则 | dev |

视频工作台暂无可靠磁盘特征（视频项目多为素材目录），v1 不自动识别、仅手动切换——`suggestFor` 不实现即天然如此。

**意图路由**：`runserver` 意图已有按项目类型分流先例（`_handle_runserver` → `_handle_mobile_runserver`），game/video 沿用同一模式：web 技术栈的游戏/视频项目（Vite/webpack）直接复用 `workspace_dev`；引擎项目（godot/unity）v1 不做进程托管，回复引导用终端跑引擎命令。`actionResult` 新 kind（如 `gamerun`）由对应插件消费，后端只负责产出。

**不新增端点**：`GET /workspace/project-type` 响应加一个字段，向后兼容。

## 7. keep-alive 策略

- **页签级**（插件内部）：沿用现状——常驻 + hidden 切换，Editor/DiffView/TerminalPanel/SshPanel/Preview/MobilePreview 全保留。
- **插件级**（宿主）：**激活过的插件常驻挂载**（hidden 切换），未激活过的从不挂载。理由：进程在后端不怕卸载，但 Preview iframe 重挂会丢 Web 应用运行态、MobilePreview 帧缓存会清空——与页签 keep-alive 同一权衡。工作台数量 ≤3，内存可接受。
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
- 同样只写一个插件文件 + registry 一行。

两者都不需要改宿主、契约或后端进程托管——这就是本次抽取的验收标准。

## 9. 实施步骤（等价重构，每步可独立验证）

1. **抽 kit**：从 LocalWorkbench 右栏抽出 TabStrip/KeepAliveSection/SidePanelShell 到 `host/kit.tsx`（纯搬移，LocalWorkbench 改为引用）。
2. **立契约**：写 `host/types.ts` + `host/registry.ts`（只注册 dev 占位）。
3. **迁插件**：右栏整体（含 §5 表中全部 state）迁入 `plugins/dev/DevWorkbench.tsx`；`chatActions.ts` 接管 8 种 kind；宿主右栏换成 `<WorkbenchSlot>`（切换器 + 插件挂载 + 广播）。
4. **切两层**：宿主头部加 WorkbenchSwitcher（dev 单项时外观退化为标题，不显切换器）；FormSwitcher 留在 dev 插件 headerExtras。
5. **后端字段**：`detect_project_type` 加 `workbench`；前端 suggestFor 自动切换 + localStorage 偏好。
6. **回归**：`npm run lint`；`SMOKE_ONLY=workspace`（工作台节含 SSH/移动）；手工验证——聊天「生成原型/启动并预览/提交并推送」三条链路行为与重构前一致、折叠状态持久化、workdir 切换重置手动覆盖。

预计宿主从 895 行降到 ~450 行（左栏 + 对话 + 槽位 + 弹层），dev 插件 ~500 行自包含。

## 10. 验收

- [ ] 新增一个空壳插件（如 `game`，仅一个页签占位）+ registry 一行，即出现在切换器，宿主零改动。
- [ ] dev 插件行为与现状逐项一致：页签 keep-alive、聊天动作、形态自动识别、折叠持久化。
- [ ] `detect_project_type` 对 godot/unity 目录返回 `workbench: "game"`，前端自动切到 game 插件（手动覆盖优先）。
- [ ] lint 通过；`SMOKE_ONLY=workspace` 全绿。

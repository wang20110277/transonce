// 工作台插件契约——宿主（LocalWorkbench）与插件（plugins/*）之间的唯一接口。
//
// 分层（设计 §3）：左栏（项目/对话树）与中栏（Agent 对话）是宿主永久层，
// 永不插件化；右栏 Studio 区是插件槽位，工作台插件自包含页签/面板/动作。
// 插件代码随前端构建编译期打包（可信代码），「安装」是租户级启用动作
// （后端 workbench_plugins 表落库），不是下载执行。
import type { ComponentType } from "react";
import type { ProjectTypeInfo } from "../../../types";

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

/** 插件 → 宿主事件。 */
export type WorkbenchEvent =
  | { kind: "toast"; message: string }
  | { kind: "publish"; path: string; isDir: boolean }
  | { kind: "pickWorkdir" }
  | { kind: "openPluginManager" }
  // 插件内部变更了工作区文件（如 Git 检出/丢弃）→ 请求宿主 bump refreshKey
  // （refreshKey 计数器归宿主持有，插件只请求 +1）。
  | { kind: "refresh" }
  | { kind: "askAgent"; prompt: string }; // 插件 → 宿主 → ChatPanel 预填（发送由用户确认）

/** 聊天动作（ChatPanel onActionResult 的原样透传）。 */
export type ChatAction = { kind: string } & Record<string, unknown>;

/** 注册表元数据（编译期，随构建打包）。 */
export interface WorkbenchPluginMeta {
  id: string; // "dev" | "game" | "video"
  label: string; // 开发工作台
  description: string; // 插件管理列表展示
  icon: ComponentType;
  builtin?: boolean; // 内置插件不可卸载（dev = true）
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

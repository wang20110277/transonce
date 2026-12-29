// 平台导航目录——远程 DevOps 外壳与本地工作台共用。
// 权限过滤由调用方（App / LocalWorkbench）用 can(perm) 完成。
// 注意：本地工作台（local）不在此目录——它是登录用户的顶级独立入口，
// 不受菜单权限过滤（见 App.tsx 侧边栏顶部入口按钮）。
import type { ElementType } from "react";
import {
  LayoutDashboard, FolderKanban, CalendarClock, FileText, ListChecks, TestTube2,
  Package, Workflow, Rocket, Server, Activity, Bell, BellRing, Bot, Users, GitBranch, Blocks, Puzzle,
} from "lucide-react";

export type ViewId =
  | "dashboard" | "projects" | "meetings" | "requirements" | "development" | "local"
  | "testing" | "repos" | "artifacts" | "pipelines" | "deployment" | "environments"
  | "monitoring" | "alerts" | "alert-settings" | "integrations" | "plugins" | "agents" | "team";

export const NAV: { group: string; items: { id: ViewId; label: string; icon: ElementType; perm: string }[] }[] = [
  { group: "总览", items: [{ id: "dashboard", label: "工作台", icon: LayoutDashboard, perm: "dashboard" }] },
  {
    group: "立项",
    items: [
      { id: "projects", label: "项目管理", icon: FolderKanban, perm: "projects" },
    ],
  },
  {
    group: "研发",
    items: [
      { id: "meetings", label: "沟通管理", icon: CalendarClock, perm: "meetings" },
      { id: "requirements", label: "需求管理", icon: FileText, perm: "requirements" },
      { id: "development", label: "研发管理", icon: ListChecks, perm: "development" },
      { id: "testing", label: "测试管理", icon: TestTube2, perm: "testing" },
    ],
  },
  {
    group: "交付",
    items: [
      { id: "repos", label: "代码管理", icon: GitBranch, perm: "repos" },
      { id: "pipelines", label: "持续集成", icon: Workflow, perm: "pipelines" },
      { id: "artifacts", label: "制品管理", icon: Package, perm: "artifacts" },
      { id: "deployment", label: "部署管理", icon: Rocket, perm: "deployment" },
    ],
  },
  {
    group: "运维",
    items: [
      { id: "monitoring", label: "运维监控", icon: Activity, perm: "monitoring" },
      { id: "alerts", label: "告警中心", icon: Bell, perm: "alerts" },
    ],
  },
  {
    group: "配置",
    items: [
      { id: "integrations", label: "集成配置", icon: Blocks, perm: "integrations" },
      { id: "plugins", label: "插件管理", icon: Puzzle, perm: "role.manage" },
      { id: "environments", label: "环境配置", icon: Server, perm: "environments" },
      { id: "alert-settings", label: "告警配置", icon: BellRing, perm: "alert.channel.manage" },
    ],
  },
  {
    group: "协作",
    items: [
      { id: "agents", label: "智能体", icon: Bot, perm: "agents" },
      { id: "team", label: "团队管理", icon: Users, perm: "team" },
    ],
  },
];

export const TITLES: Record<ViewId, string> = {
  dashboard: "工作台", projects: "项目管理", meetings: "沟通管理", requirements: "需求管理",
  development: "研发管理", local: "本地工作台", testing: "测试管理", repos: "代码管理", artifacts: "制品管理",
  pipelines: "持续集成", deployment: "部署管理", environments: "环境配置", monitoring: "运维监控",
  alerts: "告警中心", "alert-settings": "告警配置", integrations: "集成配置", plugins: "插件管理",
  agents: "智能体", team: "团队管理",
};

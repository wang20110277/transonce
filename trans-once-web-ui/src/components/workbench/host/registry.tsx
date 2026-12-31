// 编译期注册表：全部可用工作台插件（代码随构建打包）。
// 安装态由后端 workbench_plugins 表决定展示——未安装的插件不挂载组件、
// 不出现在切换器。新增工作台 = 新增 plugins/<id>/ 目录 + 这里加一行，
// 宿主与插件管理零改动（后端白名单同步加 id，见 routers/workspace.py）。
// game 已升级为 business（业务工作台，0017 迁移改存量安装行）；game 插件
// 代码保留在 plugins/game/ 但不再注册——存量租户自动渲染业务工作台。
// 顺序即展示顺序（切换器/插件管理）：business 在 dev 前（主入口）。
import { DevWorkbench } from "../plugins/dev/DevWorkbench";
import { BusinessWorkbench } from "../plugins/business/BusinessWorkbench";
import { lazy, Suspense } from "react";
import { Box } from "lucide-react";
import type { WorkbenchPlugin } from "./types";

const Studio = lazy(() => import("../plugins/design/Studio"));

export const WORKBENCH_PLUGINS: WorkbenchPlugin[] = [
  BusinessWorkbench,
  DevWorkbench,
  {
    id: "design", builtin: true, label: "设计工作台", icon: Box,
    description: "三维建模、材质灯光、转台动画和视频导出",
    component: ({ ctx }) => <Suspense fallback="正在加载三维编辑器…">
      <Studio key={JSON.stringify([ctx.tid, ctx.workdir])} ctx={ctx} />
    </Suspense>,
  },
];

export const BUILTIN_PLUGIN_IDS = WORKBENCH_PLUGINS.filter(p => p.builtin).map(p => p.id);

export function pluginById(id: string): WorkbenchPlugin | undefined {
  return WORKBENCH_PLUGINS.find((p) => p.id === id);
}

// 编译期注册表：全部可用工作台插件（代码随构建打包）。
// 安装态由后端 workbench_plugins 表决定展示——未安装的插件不挂载组件、
// 不出现在切换器。新增工作台 = 新增 plugins/<id>/ 目录 + 这里加一行，
// 宿主与插件管理零改动（后端白名单同步加 id，见 routers/workspace.py）。
import { Gamepad2 } from "lucide-react";
import { DevWorkbench } from "../plugins/dev/DevWorkbench";
import { GameWorkbench } from "../plugins/game/GameWorkbench";
import type { WorkbenchPlugin } from "./types";

export const WORKBENCH_PLUGINS: WorkbenchPlugin[] = [
  DevWorkbench,
  GameWorkbench,
  // 后续工作台按同一契约接入（空壳占位即可出现在插件管理并可安装）：
  // VideoWorkbench,
];

export const BUILTIN_PLUGIN_IDS = ["dev"];

export function pluginById(id: string): WorkbenchPlugin | undefined {
  return WORKBENCH_PLUGINS.find((p) => p.id === id);
}


// 工作台切换器：只列已安装且启用的插件（安装制）。单项时退化为标题
// 不显切换器；多项时渲染分段控件。点击即切（写 localStorage 持久化）。
import type { WorkbenchPlugin } from "./types";

export const ACTIVE_PLUGIN_STORAGE_KEY = "transonce.localworkbench.plugin";

export function readActivePluginId(): string | null {
  return localStorage.getItem(ACTIVE_PLUGIN_STORAGE_KEY);
}

export function writeActivePluginId(id: string) {
  localStorage.setItem(ACTIVE_PLUGIN_STORAGE_KEY, id);
}

export function WorkbenchSwitcher({
  plugins,
  activeId,
  onSwitch,
}: {
  plugins: WorkbenchPlugin[];
  activeId: string;
  onSwitch: (id: string) => void;
}) {
  if (plugins.length <= 1) {
    // 单项退化：只显标题（无切换意义）。
    const current = plugins[0];
    if (!current) return null;
    return (
      <div className="flex items-center gap-2 min-w-0">
        <current.icon className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
        <p className="text-[13px] font-semibold truncate">{current.label}</p>
      </div>
    );
  }
  return (
    <div className="flex items-center rounded-lg border p-0.5 text-xs min-w-0 overflow-x-auto [scrollbar-width:none]">
      {plugins.map((p) => (
        <button
          key={p.id}
          onClick={() => onSwitch(p.id)}
          title={p.description}
          className={`flex items-center gap-1 rounded-md px-2 py-0.5 transition-colors whitespace-nowrap ${p.id === activeId ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}
        >
          <p.icon className="w-3 h-3" /> {p.label}
        </button>
      ))}
    </div>
  );
}

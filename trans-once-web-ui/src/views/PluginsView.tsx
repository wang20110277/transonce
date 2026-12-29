// 插件管理（远程 DevOps 外壳页）——浏览注册表全部工作台插件，
// 安装/卸载/启停（租户级，role.manage）。与本地工作台内的插件管理弹层
// （PluginManagerModal）复用同一列表组件。
import { PluginManagerList } from "../components/workbench/host/PluginManagerModal";
import { useSession } from "../lib/session";

export function PluginsView() {
  const tid = useSession((s) => s.currentTenant?.tenant.id ?? "");
  if (!tid) return null;
  return (
    <div className="max-w-3xl mx-auto space-y-4">
      <div>
        <h1 className="text-lg font-bold tracking-tight">插件管理</h1>
        <p className="text-sm text-muted-foreground mt-1">
          工作台以插件形式提供：安装后出现在本地工作台右栏，卸载/停用后立即隐藏（进程与数据不受影响）。安装是租户级动作，全员可见。
        </p>
      </div>
      <PluginManagerList tid={tid} />
    </div>
  );
}

// 插件管理——浏览注册表全部工作台插件，安装/卸载/启停（租户级，role.manage）。
// 两种形态复用同一组件：工作台内弹层（Modal）与远程外壳页（PluginsView 内嵌）。
// 内置插件（dev）安装后隐藏卸载按钮（API 也拒绝，双保险）。
import { useCallback, useEffect, useState } from "react";
import { Check, Loader2, Puzzle, X } from "lucide-react";
import { api } from "../../../services/api";
import { can } from "../../../lib/session";
import { Button } from "@/components/ui/button";
import { Modal } from "../../TeamSelect";
import { WORKBENCH_PLUGINS } from "./registry";

export type WorkbenchPluginState = {
  pluginId: string;
  installed: boolean;
  enabled: boolean;
  builtin: boolean;
  installedAt: string | null;
  installedBy: string | null;
};

export function usePluginStates(tid: string) {
  const [states, setStates] = useState<WorkbenchPluginState[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(() => {
    if (!tid) return;
    setLoading(true);
    api.workspace.plugins(tid)
      .then((r) => setStates(r.items))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
  }, [tid]);

  useEffect(reload, [reload]);

  const act = useCallback(async (pluginId: string, action: "install" | "uninstall" | "enable" | "disable") => {
    setBusyId(pluginId);
    setError(null);
    try {
      await api.workspace.pluginAction(tid, pluginId, action);
      reload();
      return null;
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setError(msg);
      return msg;
    } finally {
      setBusyId(null);
    }
  }, [tid, reload]);

  return { states, loading, busyId, error, act, reload };
}

export function PluginManagerList({ tid, onChanged }: { tid: string; onChanged?: () => void }) {
  const { states, loading, busyId, error, act } = usePluginStates(tid);
  const isAdmin = can("role.manage");

  const run = async (pluginId: string, action: "install" | "uninstall" | "enable" | "disable") => {
    const err = await act(pluginId, action);
    if (!err) onChanged?.();
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center py-10 text-muted-foreground">
        <Loader2 className="w-5 h-5 animate-spin" />
      </div>
    );
  }

  return (
    <div className="space-y-2">
      {error && <p className="text-xs text-destructive">{error}</p>}
      {!isAdmin && (
        <p className="text-xs text-muted-foreground">安装/卸载/启停需要「角色权限管理」权限（仅管理员可操作）。</p>
      )}
      {WORKBENCH_PLUGINS.map((p) => {
        const state = states.find((s) => s.pluginId === p.id);
        const installed = state?.installed ?? false;
        const enabled = state?.enabled ?? false;
        const busy = busyId === p.id;
        return (
          <div key={p.id} className="flex items-center gap-3 rounded-lg border px-3 py-2.5">
            <div className="w-9 h-9 rounded-lg bg-primary/10 text-primary flex items-center justify-center shrink-0">
              <p.icon className="w-4.5 h-4.5" />
            </div>
            <div className="min-w-0 flex-1">
              <p className="text-sm font-medium flex items-center gap-1.5">
                {p.label}
                {p.builtin && <span className="text-[10px] rounded bg-muted px-1.5 py-0.5 text-muted-foreground">内置</span>}
              </p>
              <p className="text-xs text-muted-foreground truncate">{p.description}</p>
            </div>
            {!isAdmin ? (
              <span className="text-xs text-muted-foreground shrink-0">
                {installed ? (enabled ? "已启用" : "已停用") : "未安装"}
              </span>
            ) : !installed ? (
              <Button size="sm" variant="outline" disabled={busy} onClick={() => void run(p.id, "install")}>
                {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Puzzle className="w-3.5 h-3.5 mr-1" />}
                安装
              </Button>
            ) : (
              <div className="flex items-center gap-1.5 shrink-0">
                {enabled ? (
                  <Button size="sm" variant="outline" disabled={busy} onClick={() => void run(p.id, "disable")}>
                    <X className="w-3.5 h-3.5 mr-1" /> 停用
                  </Button>
                ) : (
                  <Button size="sm" variant="outline" disabled={busy} onClick={() => void run(p.id, "enable")}>
                    <Check className="w-3.5 h-3.5 mr-1" /> 启用
                  </Button>
                )}
                {!p.builtin && (
                  <Button size="sm" variant="ghost" className="text-destructive hover:text-destructive" disabled={busy} onClick={() => void run(p.id, "uninstall")}>
                    卸载
                  </Button>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

/** 工作台内弹层形态（Studio 头部 Puzzle 按钮 / 空态「安装工作台」直达）。 */
export function PluginManagerModal({ tid, onClose, onChanged }: { tid: string; onClose: () => void; onChanged?: () => void }) {
  return (
    <Modal title="插件管理" onClose={onClose}>
      <div className="space-y-3">
        <p className="text-sm text-muted-foreground">
          工作台以插件形式提供：安装后出现在右侧工作台，卸载/停用后立即隐藏（进程与数据不受影响）。
        </p>
        <PluginManagerList tid={tid} onChanged={onChanged} />
      </div>
    </Modal>
  );
}

// WorkbenchSlot——右栏插件槽位（唯一可变层）。
//
// 职责（设计 §3/§5/§6）：
// - 拉取安装态（GET /workspace/plugins/installed）过滤编译期注册表；
// - 空态：引导空态 + 自动收窄（宽度让给中栏对话），管理员直达插件管理；
// - keep-alive：激活过的已安装插件常驻挂载（hidden 切换），卸载/停用后
//   立即卸载组件（进程在后端不受影响）；
// - 聊天动作广播：激活插件先试 handleChatAction，再按注册表顺序试其余
//   已挂载插件；都没消费 → 兜底 toast「当前工作台不支持该动作」；
// - 自动识别降级为建议：workdir 变化调 projectType，识别出的工作台未安装
//   → 「安装 X 工作台」提示；已安装未激活 → 「切换到 X」提示（不自动切）。
import { useEffect, useMemo, useRef, useState } from "react";
import {
  Blocks, Loader2, Maximize2, Minimize2, PanelLeftClose, PanelLeftOpen, Puzzle, ShieldAlert,
} from "lucide-react";
import { api } from "../../../services/api";
import { can } from "../../../lib/session";
import { Button } from "@/components/ui/button";
import { WORKBENCH_PLUGINS, pluginById } from "./registry";
import { WorkbenchSwitcher, readActivePluginId, writeActivePluginId } from "./WorkbenchSwitcher";
import { PluginManagerModal } from "./PluginManagerModal";
import type { ChatAction, WorkbenchContext, WorkbenchEvent, WorkbenchPlugin } from "./types";

/** 工作台专属动作 kind：未被任何已装插件消费时宿主才提示兜底 toast。 */
const WORKBENCH_ACTION_KINDS = new Set([
  "prototype", "prototypeExit", "devserver", "mobilepreview", "gamepreview", "file", "delete", "gitcommit",
]);

export function WorkbenchSlot({
  tid,
  workdir,
  refreshKey,
  fullscreen,
  onFullscreenChange,
  collapsed,
  onToggleCollapsed,
  onEvent,
  onEmptyChange,
}: {
  tid: string;
  workdir: string | null;
  refreshKey: number;
  fullscreen: boolean;
  onFullscreenChange: (value: boolean) => void;
  collapsed: boolean;
  onToggleCollapsed: () => void;
  /** 插件 → 宿主事件（宿主据 kind 分发：toast/publish/pickWorkdir/askAgent/refresh）。 */
  onEvent: (event: WorkbenchEvent) => void;
  /** 安装态变化回调：空（无已装插件）时宿主让插件区收窄、中栏对话占主宽度。 */
  onEmptyChange?: (empty: boolean) => void;
}) {
  const [installedIds, setInstalledIds] = useState<string[] | null>(null); // null = 加载中
  const [activeId, setActiveId] = useState<string>(() => readActivePluginId() ?? "");
  const [managerOpen, setManagerOpen] = useState(false);
  const [suggestion, setSuggestion] = useState<{ pluginId: string; installed: boolean } | null>(null);
  // 已挂载插件（激活过的常驻 keep-alive；卸载/停用后移除）。
  const [mountedIds, setMountedIds] = useState<string[]>([]);
  const isAdmin = can("role.manage");

  // 安装态拉取：挂载时 + 弹层关闭时（安装/卸载/启停后刷新）。
  const reloadInstalled = () => {
    if (!tid) return;
    api.workspace.installedPlugins(tid)
      .then((r) => setInstalledIds(r.items))
      .catch(() => setInstalledIds([]));
  };
  useEffect(reloadInstalled, [tid]); // eslint-disable-line react-hooks/exhaustive-deps

  const installedPlugins = useMemo<WorkbenchPlugin[]>(
    () => (installedIds ?? []).map((id) => pluginById(id)).filter((p): p is WorkbenchPlugin => Boolean(p)),
    [installedIds],
  );

  // 空态上报宿主（加载中不算空——避免闪烁）：中栏对话为主工作面。
  const isEmpty = installedIds !== null && installedPlugins.length === 0;
  useEffect(() => {
    onEmptyChange?.(isEmpty);
    if (isEmpty) onFullscreenChange(false);
  }, [isEmpty, onEmptyChange, onFullscreenChange]);

  useEffect(() => {
    if (!fullscreen || managerOpen) return;
    const restore = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || document.fullscreenElement) return;
      if (document.querySelector('[role="dialog"], dialog[open], [aria-modal="true"]')) return;
      onFullscreenChange(false);
    };
    window.addEventListener("keydown", restore);
    return () => window.removeEventListener("keydown", restore);
  }, [fullscreen, managerOpen, onFullscreenChange]);

  // 激活插件 = localStorage 记忆 ∩ 已安装列表（卸载/停用后回落到第一个）。
  const effectiveActiveId = useMemo(() => {
    if (installedPlugins.some((p) => p.id === activeId)) return activeId;
    return installedPlugins[0]?.id ?? "";
  }, [installedPlugins, activeId]);

  useEffect(() => {
    if (effectiveActiveId && effectiveActiveId !== activeId) {
      setActiveId(effectiveActiveId);
      writeActivePluginId(effectiveActiveId);
    }
  }, [effectiveActiveId, activeId]);

  // keep-alive 挂载集：激活过的已安装插件常驻；从已安装列表消失的立即卸载。
  useEffect(() => {
    setMountedIds((prev) => {
      const next = prev.filter((id) => installedIds?.includes(id));
      if (effectiveActiveId && !next.includes(effectiveActiveId)) next.push(effectiveActiveId);
      return next;
    });
  }, [effectiveActiveId, installedIds]);

  // 自动识别降级为建议：workdir 变化调 projectType（不自动切、不自动装）。
  useEffect(() => {
    if (!tid || !workdir) {
      setSuggestion(null);
      return;
    }
    let cancelled = false;
    api.workspace.projectType(tid, workdir)
      .then((info) => {
        if (cancelled) return;
        const suggested = WORKBENCH_PLUGINS.find((p) => p.suggestFor?.(info));
        if (!suggested) {
          setSuggestion(null);
          return;
        }
        const installed = installedIds?.includes(suggested.id) ?? false;
        setSuggestion(installed && suggested.id === effectiveActiveId ? null : { pluginId: suggested.id, installed });
      })
      .catch(() => setSuggestion(null));
    return () => { cancelled = true; };
  }, [tid, workdir, installedIds, effectiveActiveId]);

  // 聊天动作广播入口（宿主经 ref 调用——避免把广播函数塞进渲染路径）。
  const broadcastRef = useRef<(action: ChatAction) => void>(() => {});
  broadcastRef.current = (action: ChatAction) => {
    // 激活插件先试，再按注册表顺序试其余已挂载插件。
    const ordered = [
      ...installedPlugins.filter((p) => p.id === effectiveActiveId),
      ...installedPlugins.filter((p) => p.id !== effectiveActiveId && mountedIds.includes(p.id)),
    ];
    for (const p of ordered) {
      const ctx = makeCtx(p.id);
      if (p.handleChatAction?.(action, ctx)) return;
    }
    // 兜底：仅工作台专属动作未消费才提示（不静默丢弃）；平台动作
    // （requirement/tasks/none/error 等）本就与工作台无关，不弹干扰用户。
    if (WORKBENCH_ACTION_KINDS.has(action.kind)) {
      onEvent({ kind: "toast", message: "当前工作台不支持该动作" });
    }
  };
  // 宿主广播句柄（LocalWorkbench 经 useImperativeHandle/直接函数调用）。
  broadcastHandle.broadcast = (action) => broadcastRef.current(action);

  const switchTo = (id: string) => {
    setActiveId(id);
    writeActivePluginId(id);
  };

  // 插件 ctx 工厂：每次渲染传入，插件不持有宿主 state。
  const makeCtx = (pluginId: string): WorkbenchContext => ({
    tid,
    workdir,
    active: pluginId === effectiveActiveId,
    refreshKey,
    emit: onEvent,
  });

  const suggestionPlugin = suggestion ? pluginById(suggestion.pluginId) : null;

  // 折叠态：整栏收成窄条（不卸载组件——keep-alive 语义）。
  if (collapsed) {
    return (
      <div className="w-12 bg-card border-l flex flex-col items-center py-3 gap-2 shrink-0">
        <Button variant="ghost" size="icon" className="h-8 w-8" title="展开工作台" onClick={onToggleCollapsed}>
          <PanelLeftOpenIcon />
        </Button>
        <div className="flex-1 flex flex-col items-center justify-center gap-2 text-muted-foreground">
          <Blocks className="w-4 h-4" title="工作台（已折叠）" />
        </div>
      </div>
    );
  }

  return (
    // 空态自动收窄：插件区固定 360px，宽度让给中栏对话（默认主工作面）。
    <section className={`${isEmpty ? "w-[360px] shrink-0 border-l" : "flex-1 min-w-0"} flex flex-col`}>
      {/* 槽位头部：切换器（已安装）+ 建议提示 + 插件管理入口 + 折叠 */}
      <div className="h-9 px-3 flex items-center gap-2 border-b shrink-0">
        {installedPlugins.length > 0 ? (
          <WorkbenchSwitcher plugins={installedPlugins} activeId={effectiveActiveId} onSwitch={switchTo} />
        ) : (
          <div className="flex items-center gap-2 min-w-0">
            <Blocks className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
            <p className="text-[13px] font-semibold truncate">工作台</p>
          </div>
        )}
        {suggestionPlugin && (
          <button
            className="text-[11px] text-primary hover:underline shrink-0 flex items-center gap-1"
            title={suggestion?.installed ? `切换到${suggestionPlugin.label}` : `检测到对应项目，安装${suggestionPlugin.label}`}
            onClick={() => {
              if (suggestion?.installed) switchTo(suggestion.pluginId);
              else setManagerOpen(true);
            }}
          >
            <suggestionPlugin.icon className="w-3 h-3" />
            {suggestion?.installed ? `切换到${suggestionPlugin.label}` : `安装${suggestionPlugin.label}`}
          </button>
        )}
        <div className="flex-1" />
        <Button variant="ghost" size="icon" className="h-7 w-7" title="插件管理（安装/卸载/启停工作台）" onClick={() => setManagerOpen(true)}>
          <Puzzle className="w-3.5 h-3.5" />
        </Button>
        {effectiveActiveId && (
          <Button variant="ghost" size="icon" className="h-7 w-7 shrink-0"
            title={fullscreen ? "恢复布局（Esc）" : "全屏展示"}
            aria-label={fullscreen ? "恢复布局" : "全屏展示"}
            onClick={() => onFullscreenChange(!fullscreen)}>
            {fullscreen ? <Minimize2 className="w-3.5 h-3.5" /> : <Maximize2 className="w-3.5 h-3.5" />}
          </Button>
        )}
        {!fullscreen && (
          <Button variant="ghost" size="icon" className="h-7 w-7" title="折叠工作台（对话区占满窗口）" onClick={onToggleCollapsed}>
            <PanelLeftCloseIcon />
          </Button>
        )}
      </div>

      {/* 插件主体：空态 / keep-alive 挂载区 */}
      {installedIds === null ? (
        <div className="flex-1 flex items-center justify-center text-muted-foreground">
          <Loader2 className="w-5 h-5 animate-spin" />
        </div>
      ) : installedPlugins.length === 0 ? (
        <EmptyGuide isAdmin={isAdmin} onOpenManager={() => setManagerOpen(true)} />
      ) : (
        <div className="flex-1 min-h-0 flex">
          {mountedIds.map((id) => {
            const plugin = pluginById(id);
            if (!plugin) return null;
            const Cmp = plugin.component;
            return (
              <div key={id} className={`flex-1 min-w-0 flex ${id === effectiveActiveId ? "" : "hidden"}`}>
                <Cmp ctx={makeCtx(id)} />
              </div>
            );
          })}
        </div>
      )}

      {/* 插件管理弹层（工作台内直达，不必跳回远程外壳） */}
      {managerOpen && (
        <PluginManagerModal
          tid={tid}
          onClose={() => setManagerOpen(false)}
          onChanged={reloadInstalled}
        />
      )}
    </section>
  );
}

/** 引导空态：尚未安装任何工作台插件——中栏对话为主工作面。 */
function EmptyGuide({ isAdmin, onOpenManager }: { isAdmin: boolean; onOpenManager: () => void }) {
  return (
    <div className="flex-1 flex flex-col items-center justify-center gap-3 p-8 text-center">
      <div className="w-12 h-12 rounded-2xl bg-muted flex items-center justify-center">
        <Blocks className="w-6 h-6 text-muted-foreground" />
      </div>
      <p className="font-medium">尚未安装工作台插件</p>
      <p className="text-sm text-muted-foreground max-w-[320px]">
        工作台是可选能力：安装后可在此预览、编辑、跑终端。左侧对话不受影响，随时可用。
      </p>
      {isAdmin ? (
        <Button size="sm" onClick={onOpenManager}>
          <Puzzle className="w-3.5 h-3.5 mr-1" /> 安装工作台
        </Button>
      ) : (
        <p className="text-xs text-muted-foreground flex items-center gap-1.5">
          <ShieldAlert className="w-3.5 h-3.5" /> 联系管理员在「插件管理」中安装
        </p>
      )}
    </div>
  );
}

function PanelLeftOpenIcon() {
  return <PanelLeftOpen className="w-4 h-4 rotate-180" />;
}
function PanelLeftCloseIcon() {
  return <PanelLeftClose className="w-4 h-4 rotate-180" />;
}
// 宿主广播句柄：LocalWorkbench 收到 actionResult 后调用
// broadcastHandle.broadcast(action)——槽位内部按序分发给插件。
export const broadcastHandle: { broadcast: (action: ChatAction) => void } = {
  broadcast: () => {},
};

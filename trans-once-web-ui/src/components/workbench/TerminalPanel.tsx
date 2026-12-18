// 工作台终端多开容器——管理多个后端 PTY 会话的标签页。
//
// 职责边界：TerminalView 是「单会话面板」（给定 sid 渲染一个活 shell），
// 本容器负责会话集合的生命周期：
// - 挂载/切租户时 terminalList 恢复该用户**全部**活会话——重开页面/切回
//   终端 tab 能接回多个 shell，不止最新一个；
// - 顶部 tab 栏每个会话一个标签（悬停出关闭），+ 号开新会话（cwd 锚定
//   当前工作目录）；关闭 tab = 杀对应 shell（terminalClose）并从列表移除；
// - 空态提示新建；超出后端上限（默认 6）时 open 报错透传提示。
// - keep-alive：所有 TerminalView 常驻，hidden 切活跃 tab——xterm DOM 与
//   轮询各自独立，切 tab 不重建不丢屏；隐藏面板（切离终端 tab）时停轮询。
import { useCallback, useEffect, useRef, useState } from "react";
import { Plus, SquareTerminal, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { TerminalView } from "./TerminalView";
import { api } from "../../services/api";

type TermTab = { sid: string; cwd: string; label: string };

const baseLabel = (cwd: string) => {
  if (!cwd) return "终端";
  return cwd.split("/").pop() || cwd;
};

export function TerminalPanel({ tid, root, visible, hidden = false }: {
  tid: string;
  root: string;
  /** 终端 tab 整体是否活跃（控制内部轮询）；false 时 shell 照活、轮询停。 */
  visible: boolean;
  /** keep-alive 隐藏（切离终端 tab）：整个面板 DOM 保留。 */
  hidden?: boolean;
}) {
  const [tabs, setTabs] = useState<TermTab[]>([]);
  const [activeSid, setActiveSid] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // root 可能随工作目录切换变化：open 时读到最新值。
  const rootRef = useRef(root);
  rootRef.current = root;
  // tabs 的稳定镜像：removeTab 需据此算「移除后该激活谁」。
  const tabsRef = useRef<TermTab[]>([]);
  tabsRef.current = tabs;

  const openNew = useCallback(async () => {
    if (!tid) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.workspace.terminalOpen(tid, rootRef.current || undefined);
      const info = res.info;
      setTabs((t) => [...t.filter((x) => x.sid !== info.id), { sid: info.id, cwd: info.cwd, label: baseLabel(info.cwd) }]);
      setActiveSid(info.id);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }, [tid]);

  // 挂载/切租户：恢复该用户全部活会话；没有则自动新开一个。
  useEffect(() => {
    let cancelled = false;
    (async () => {
      if (!tid) return;
      try {
        const { items } = await api.workspace.terminalList(tid);
        const live = items.filter((s) => s.state === "running");
        if (live.length) {
          if (!cancelled) {
            const restored = live.map((s) => ({ sid: s.id, cwd: s.cwd, label: baseLabel(s.cwd) }));
            setTabs(restored);
            setActiveSid((prev) => (restored.some((t) => t.sid === prev) ? prev : restored[0].sid));
          }
          return;
        }
      } catch {
        /* 列表失败照常新开 */
      }
      if (!cancelled) void openNew();
    })();
    return () => {
      cancelled = true;
    };
  }, [tid, openNew]);

  const removeTab = useCallback((sid: string) => {
    const rest = tabsRef.current.filter((t) => t.sid !== sid);
    setTabs(rest);
    setActiveSid((prev) => (prev === sid ? (rest[rest.length - 1]?.sid ?? null) : prev));
  }, []);

  // TerminalView 回调：会话结束（自然退出/后端回收/用户点关闭）→ 回收 + 移除。
  const handleClose = useCallback(
    (sid: string) => {
      if (tid) void api.workspace.terminalClose(tid, sid).catch(() => {});
      removeTab(sid);
    },
    [tid, removeTab],
  );

  return (
    <div hidden={hidden} className="flex-1 min-w-0 flex flex-col bg-[#0d0d12]">
      {/* tab 栏：会话标签（悬停出关闭）+ 新建 */}
      <div className="flex items-center gap-1 px-2 h-9 border-b border-zinc-800/80 text-[11px] text-zinc-400 shrink-0 overflow-x-auto">
        <SquareTerminal className="w-3.5 h-3.5 text-sky-400/80 shrink-0" />
        {tabs.map((t) => {
          const active = t.sid === activeSid;
          return (
            <div
              key={t.sid}
              title={`会话 ${t.sid.split(":").pop()} · ${t.cwd || "沙箱工作区"}`}
              className={`group flex items-center gap-1 rounded px-2 py-0.5 shrink-0 border transition-colors ${
                active
                  ? "bg-zinc-800 text-zinc-100 border-zinc-700"
                  : "text-zinc-400 hover:text-zinc-200 border-transparent hover:bg-zinc-800/50"
              }`}
            >
              <button className="truncate max-w-[120px]" onClick={() => setActiveSid(t.sid)}>
                {t.label}
              </button>
              <button
                className={`${active ? "" : "opacity-0 group-hover:opacity-100"} text-zinc-500 hover:text-rose-400 transition-opacity`}
                title="关闭会话（结束 shell 进程）"
                onClick={() => handleClose(t.sid)}
              >
                <X className="w-3 h-3" />
              </button>
            </div>
          );
        })}
        <button
          className="flex items-center justify-center w-5 h-5 rounded text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800 shrink-0"
          title="新建终端会话"
          onClick={() => void openNew()}
          disabled={busy}
        >
          <Plus className="w-3.5 h-3.5" />
        </button>
        <div className="flex-1" />
      </div>
      {error && <div className="px-3 py-1.5 border-b border-zinc-800/80 text-[11px] text-destructive shrink-0">{error}</div>}
      {/* 会话面板区：多 TerminalView 常驻，hidden 切活跃 tab（keep-alive） */}
      {tabs.length === 0 ? (
        <div className="flex-1 flex flex-col items-center justify-center gap-3 text-zinc-500">
          <SquareTerminal className="w-8 h-8" />
          <p className="text-xs">还没有终端会话</p>
          <Button variant="outline" size="sm" onClick={() => void openNew()} disabled={busy}>
            <Plus className="w-3.5 h-3.5" /> 新建终端
          </Button>
        </div>
      ) : (
        <div className="flex-1 min-h-0 flex">
          {tabs.map((t) => (
            <TerminalView
              key={t.sid}
              tid={tid}
              sid={t.sid}
              visible={visible && t.sid === activeSid}
              hidden={t.sid !== activeSid}
              onClose={() => handleClose(t.sid)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

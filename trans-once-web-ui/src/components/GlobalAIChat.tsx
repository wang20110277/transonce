// 浮动 Agent 对话——远程 DevOps 外壳上的全局对话入口（球 + 抽屉）。
// 会话状态走 useChatSession；消息流/输入区渲染复用 ChatPanel。
import { useEffect, useState } from "react";
import { Bot, X, Plus, MessageSquare, Trash2, Minimize2, Maximize2, ChevronDown } from "lucide-react";
import { motion, AnimatePresence } from "motion/react";
import { Button } from "@/components/ui/button";
import { ChatPanel } from "./chat/ChatPanel";
import { useSession } from "../lib/session";
import { useChatSession } from "../lib/useChatSession";

type ChatEventDetail = { content?: string; context?: Record<string, unknown> };

export function GlobalAIChat() {
  const tenant = useSession((s) => s.currentTenant);
  const [open, setOpen] = useState(false);
  const [minimized, setMinimized] = useState(false);
  const [showList, setShowList] = useState(false);
  const tid = tenant?.tenant.id ?? null;
  const session = useChatSession(tid);
  const {
    conversations, activeId, messages, agent, loading,
    context, setContext, send, removeConversation, newConversation, openConversation,
  } = session;

  useEffect(() => {
    const handler = (ev: Event) => {
      const d = (ev as CustomEvent<ChatEventDetail>).detail ?? {};
      setOpen(true);
      setMinimized(false);
      if (d.context) setContext(d.context);
      if (d.content) {
        void send(d.content, d.context ?? context ?? undefined);
      }
    };
    window.addEventListener("transonce:chat", handler as EventListener);
    return () => window.removeEventListener("transonce:chat", handler as EventListener);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tid, activeId, context]);

  if (!tenant) return null;

  return (
    <>
      <AnimatePresence>
        {!open && (
          <motion.button
            key="launcher"
            initial={{ scale: 0, opacity: 0 }}
            animate={{ scale: 1, opacity: 1 }}
            exit={{ scale: 0, opacity: 0 }}
            onClick={() => setOpen(true)}
            className="fixed bottom-6 right-6 z-50 h-14 w-14 rounded-full bg-primary text-primary-foreground shadow-xl shadow-primary/30 flex items-center justify-center hover:scale-105 transition-transform"
            title="打开 Agent 对话"
          >
            <Bot className="w-6 h-6" />
          </motion.button>
        )}
      </AnimatePresence>

      <AnimatePresence>
        {open && (
          <motion.div
            initial={{ opacity: 0, y: 24, scale: 0.98 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 24, scale: 0.98 }}
            className={`fixed z-50 bg-card border rounded-2xl shadow-2xl flex flex-col overflow-hidden ${minimized ? "bottom-6 right-6 w-[320px] h-14" : "bottom-4 right-4 w-[calc(100vw-2rem)] sm:w-[440px] h-[min(720px,calc(100vh-2rem))]"}`}
          >
            <div className="flex items-center gap-2 px-4 py-3 border-b bg-gradient-to-r from-primary/5 to-violet-500/5 shrink-0">
              <div className="w-8 h-8 rounded-full bg-primary/10 text-primary flex items-center justify-center"><Bot className="w-4 h-4" /></div>
              <div className="min-w-0 flex-1">
                <p className="text-sm font-semibold truncate">{agent?.name ?? "智能体"}</p>
                <p className="text-[10px] text-muted-foreground flex items-center gap-1"><span className={`w-1.5 h-1.5 rounded-full ${loading ? "bg-amber-500 animate-pulse" : "bg-emerald-500"}`} />{loading ? "正在执行…" : "在线 · 以你的权限工作"}</p>
              </div>
              <Button variant="ghost" size="icon" className="h-7 w-7" onClick={() => setMinimized((m) => !m)}>
                {minimized ? <Maximize2 className="w-3.5 h-3.5" /> : <Minimize2 className="w-3.5 h-3.5" />}
              </Button>
              <Button variant="ghost" size="icon" className="h-7 w-7" onClick={() => setOpen(false)}><X className="w-4 h-4" /></Button>
            </div>

            {!minimized && (
              <>
                <div className="flex items-center gap-1 px-3 py-2 border-b bg-muted/20 shrink-0">
                  <Button variant="ghost" size="sm" className="h-7 text-xs" onClick={() => setShowList((s) => !s)}>
                    <MessageSquare className="w-3.5 h-3.5 mr-1" /> 历史 <ChevronDown className={`w-3 h-3 transition-transform ${showList ? "rotate-180" : ""}`} />
                  </Button>
                  <Button variant="ghost" size="sm" className="h-7 text-xs" onClick={() => { newConversation(); setShowList(false); }}><Plus className="w-3.5 h-3.5 mr-1" /> 新对话</Button>
                  <div className="flex-1" />
                  {activeId && <Button variant="ghost" size="icon" className="h-7 w-7 text-muted-foreground" onClick={() => removeConversation(activeId)}><Trash2 className="w-3.5 h-3.5" /></Button>}
                </div>

                {showList && (
                  <div className="border-b max-h-[180px] overflow-auto shrink-0 bg-muted/10">
                    {conversations.map((c) => (
                      <button key={c.id} onClick={() => { void openConversation(c); setShowList(false); }} className={`w-full text-left px-4 py-2 text-xs hover:bg-muted/40 flex items-center gap-2 ${activeId === c.id ? "bg-primary/5" : ""}`}>
                        <MessageSquare className="w-3 h-3 text-muted-foreground shrink-0" />
                        <span className="truncate flex-1">{c.title}</span>
                        <span className="text-[10px] text-muted-foreground">{new Date(c.updatedAt).toLocaleDateString("zh-CN")}</span>
                      </button>
                    ))}
                    {!conversations.length && <p className="text-xs text-muted-foreground text-center py-3">暂无历史对话</p>}
                  </div>
                )}

                <ChatPanel session={session} className="flex-1 min-h-0" />
              </>
            )}
          </motion.div>
        )}
      </AnimatePresence>
    </>
  );
}

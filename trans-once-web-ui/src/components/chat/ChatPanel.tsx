// 对话面板——消息流 + 输入区（自 GlobalAIChat 抽取）。
// 浮动对话与本地工作台中栏共用；状态全部来自 useChatSession 实例（session prop）。
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Bot, Send, Sparkles, Loader2, Paperclip, CheckCircle2, Square, ClipboardList, ChevronRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ScrollArea } from "@/components/ui/scroll-area";
import type { ChatMessage } from "../../types";
import type { ChatSession } from "../../lib/useChatSession";

const SUGGESTIONS = [
  "为当前需求生成原型和架构",
  "把这条需求拆解为任务",
  "为需求生成代码并跑测试",
  "为这条需求跑一遍全流程",
  "检查当前环境与告警状态",
];

export function ChatPanel({
  session,
  className,
  onActionResult,
  inputToolbar,
}: {
  session: ChatSession;
  className?: string;
  /** 收到新的带动作结果的 assistant 消息时回调（本地工作台用于联动右栏预览）。 */
  onActionResult?: (result: { kind: string } & Record<string, unknown>) => void;
  /** 输入区上方工具条（如工作目录选择）——宿主自定内容，浮动对话不传则不渲染。 */
  inputToolbar?: ReactNode;
}) {
  const {
    messages, input, setInput, loading, context, setContext, error,
    activeId, send, cancel, cancelRun, runProgress,
  } = session;
  const endRef = useRef<HTMLDivElement>(null);
  // 需求选择卡片：只对最后一条 picker 消息生效（历史消息的选择器已消费）。
  const [pickedRequirement, setPickedRequirement] = useState<string | null>(null);

  // 点选需求：合成「为「标题」原消息」重发，并带 requirementId 上下文——
  // 意图分类与需求定位（_context_requirement）都能直接命中。
  const pickRequirement = (m: ChatMessage, req: { id: string; title: string }) => {
    setPickedRequirement(req.id);
    const original = messages[iBefore(messages, m)]?.content?.trim() || "";
    const composed = original && !original.includes(req.title)
      ? `为「${req.title}」${original}`
      : original || `为「${req.title}」继续`;
    void send(composed, { ...(context ?? {}), requirementId: req.id, title: req.title });
  };

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, loading]);

  useEffect(() => {
    if (!onActionResult || !messages.length) return;
    const last = messages[messages.length - 1];
    if (last?.role === "assistant" && last.actionResult?.kind) {
      onActionResult(last.actionResult as { kind: string } & Record<string, unknown>);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [messages]);

  const contextLabel = context && Object.keys(context).length
    ? String((context as { title?: string }).title ?? (context as { requirementId?: string }).requirementId ?? "已附加页面上下文")
    : null;

  return (
    <div className={`flex flex-col min-h-0 ${className ?? ""}`}>
      {contextLabel && (
        <div className="px-3 py-1.5 border-b bg-violet-500/5 shrink-0 flex items-center gap-1.5 text-[11px] text-violet-700 dark:text-violet-300">
          <Paperclip className="w-3 h-3" /> 上下文：{contextLabel}
          <button className="ml-auto text-muted-foreground hover:text-foreground" onClick={() => setContext(null)}>移除</button>
        </div>
      )}

      <ScrollArea className="flex-1 min-h-0">
        <div className="p-4 space-y-3">
          {messages.length === 0 && (
            <div className="py-6 text-center">
              <div className="w-12 h-12 rounded-2xl bg-primary/10 text-primary flex items-center justify-center mx-auto mb-3"><Sparkles className="w-6 h-6" /></div>
              <p className="text-sm font-medium">我能帮你推进整个研发链路</p>
              <p className="text-xs text-muted-foreground mt-1 max-w-[280px] mx-auto">描述你的目标，我会调用平台工具完成需求、设计、任务、代码、测试、部署与巡检。</p>
              <div className="flex flex-wrap gap-1.5 justify-center mt-4">
                {SUGGESTIONS.map((s) => (
                  <button key={s} onClick={() => send(s)} className="text-[11px] rounded-full border px-2.5 py-1 hover:border-primary/40 hover:bg-muted/40 transition-colors">{s}</button>
                ))}
              </div>
            </div>
          )}

          {messages.map((m, i) => (
            <div key={m.id ?? i} className={`flex gap-2 ${m.role === "user" ? "justify-end" : ""}`}>
              {m.role === "assistant" && (
                <div className="w-6 h-6 rounded-full bg-primary/10 text-primary flex items-center justify-center shrink-0 mt-0.5"><Bot className="w-3.5 h-3.5" /></div>
              )}
              <div className={`max-w-[85%] space-y-1 ${m.role === "user" ? "items-end" : ""}`}>
                <div className={`rounded-2xl px-3 py-2 text-sm whitespace-pre-wrap ${m.role === "user" ? "bg-primary text-primary-foreground rounded-br-sm" : "bg-muted/60 rounded-bl-sm"}`}>
                  {m.content}
                </div>
                {m.actionResult?.kind && !["confirm", "cancelled", "requirement_picker", "error"].includes(m.actionResult.kind) && (
                  <div className="flex items-center gap-1 text-[10px] text-emerald-600">
                    <CheckCircle2 className="w-3 h-3" /> 已执行：{actionLabel(m.actionResult.kind)}
                    {typeof m.actionResult.error === "string" && <span className="text-rose-600">· {m.actionResult.error}</span>}
                    {m.actionResult.kind === "chat" && Array.isArray(m.actionResult.changedFiles) && m.actionResult.changedFiles.length > 0 && (
                      <span className="text-amber-600 dark:text-amber-400">
                        · 实际改动 {m.actionResult.changedFiles.length} 个文件
                      </span>
                    )}
                  </div>
                )}
                {m.actionResult?.kind === "requirement_picker" && i === messages.length - 1 && !loading && (
                  <div className="rounded-xl border border-violet-300/60 bg-violet-50/50 dark:bg-violet-950/20 dark:border-violet-900/50 p-2 space-y-1">
                    <div className="flex items-center gap-1.5 text-[11px] text-violet-700 dark:text-violet-300 px-1 pb-0.5">
                      <ClipboardList className="w-3.5 h-3.5" /> 请选择要操作的需求：
                    </div>
                    <div className="max-h-44 overflow-auto space-y-0.5">
                      {((m.actionResult.requirements as { id: string; title: string; status?: string }[]) || []).map((r) => (
                        <button
                          key={r.id}
                          disabled={!!pickedRequirement}
                          className={`w-full flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-left transition-colors ${
                            pickedRequirement === r.id
                              ? "bg-primary/10 border border-primary/40"
                              : "border border-transparent hover:bg-muted"
                          }`}
                          onClick={() => pickRequirement(m, r)}
                        >
                          <ClipboardList className="w-3.5 h-3.5 text-violet-500 shrink-0" />
                          <span className="flex-1 min-w-0 truncate text-xs font-medium">{r.title}</span>
                          {r.status && (
                            <span className="shrink-0 text-[9px] text-muted-foreground/70 border rounded px-1 py-0.5">{statusLabel(r.status)}</span>
                          )}
                          <ChevronRight className="w-3.5 h-3.5 text-muted-foreground/50 shrink-0" />
                        </button>
                      ))}
                    </div>
                  </div>
                )}
                {m.actionResult?.kind === "confirm" && !m.actionResult.error && !loading && i === messages.length - 1 && (
                  <div className="rounded-xl border border-amber-300/70 bg-amber-50 dark:bg-amber-950/30 dark:border-amber-900/60 p-2.5 space-y-2">
                    <p className="text-[11px] text-amber-900 dark:text-amber-200">
                      {String(m.actionResult.summary ?? "该操作会修改平台状态，请确认。")}
                    </p>
                    <div className="flex gap-2">
                      <Button
                        size="sm"
                        className="h-7 text-xs"
                        onClick={() => send("确认执行", {
                          ...(context ?? {}),
                          intent: m.actionResult?.intent,
                          requirementId: m.actionResult?.requirementId,
                          environmentId: m.actionResult?.environmentId,
                        }, true)}
                      >
                        确认执行
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        className="h-7 text-xs"
                        onClick={() => send("取消", context ?? undefined)}
                      >
                        取消
                      </Button>
                    </div>
                  </div>
                )}
                {m.createdAt && <p className="text-[9px] text-muted-foreground px-1">{new Date(m.createdAt).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })}</p>}
              </div>
            </div>
          ))}

          {loading && (
            <div className="flex gap-2">
              <div className="w-6 h-6 rounded-full bg-primary/10 text-primary flex items-center justify-center shrink-0"><Bot className="w-3.5 h-3.5" /></div>
              <div className="rounded-2xl rounded-bl-sm bg-muted/60 px-3 py-2 text-sm space-y-1.5 max-w-[85%]">
                <div className="flex items-center gap-2">
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  {runProgress ? "长任务执行中（无超时，可随时停止）…" : "Agent 正在执行…"}
                </div>
                {runProgress?.events && runProgress.events.length > 0 && (
                  <div className="space-y-0.5">
                    {runProgress.events.slice(-5).map((e, i) => (
                      <p key={i} className="text-[11px] text-muted-foreground truncate">
                        · {e.message}
                      </p>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}

          {error && <div className="text-xs text-destructive bg-destructive/10 rounded-lg px-3 py-2">{error}</div>}
          <div ref={endRef} />
        </div>
      </ScrollArea>

      {inputToolbar}
      {/* 输入行：py-1.5 + h-9 输入框（border-box 含边框）= 48px，与左栏个人信息区等高 */}
      <div className="px-3 py-1.5 border-t shrink-0">
        <div className="flex items-end gap-2">
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void send(); }
            }}
            rows={1}
            placeholder="描述目标，或输入“帮我跑一遍全流程”…"
            className="flex-1 resize-none rounded-xl border bg-background px-3 py-1.5 text-sm outline-none focus:ring-1 focus:ring-ring max-h-28 h-9"
          />
          {loading && activeId ? (
            <Button
              size="icon"
              className="h-9 w-9 rounded-xl shrink-0"
              title="停止生成"
              onClick={() => (runProgress ? void cancelRun() : cancel())}
            >
              <Square className="w-4 h-4" />
            </Button>
          ) : (
            <Button size="icon" className="h-9 w-9 rounded-xl shrink-0" disabled={loading || !input.trim()} onClick={() => send()}>
              {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Send className="w-4 h-4" />}
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}

function actionLabel(kind: string): string {
  const labels: Record<string, string> = {
    requirement: "需求",
    tasks: "任务",
    artifact: "制品",
    testRun: "测试",
    pipelineRun: "流水线",
    deployment: "部署",
    autopilot: "一键研发",
    prototype: "原型",
    prototypeExit: "原型定稿",
    file: "文件",
    delete: "删除",
    gitcommit: "提交推送",
    devserver: "运行",
    none: "对话",
  };
  return labels[kind] ?? kind;
}

/** picker 消息之前最近的一条用户消息（合成重发文案时取原话）。 */
function iBefore(messages: ChatMessage[], target: ChatMessage): number {
  const idx = messages.indexOf(target);
  for (let i = idx - 1; i >= 0; i -= 1) {
    if (messages[i].role === "user") return i;
  }
  return -1;
}

/** 需求状态徽标文案（与需求管理页一致的中性短词）。 */
function statusLabel(status: string): string {
  const labels: Record<string, string> = {
    draft: "草稿",
    reviewing: "评审中",
    approved: "已评审",
    in_progress: "进行中",
    done: "已完成",
    rejected: "已驳回",
  };
  return labels[status] ?? status;
}

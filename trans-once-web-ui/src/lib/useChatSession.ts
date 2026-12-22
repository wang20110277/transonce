// Agent 对话状态钩子——自 GlobalAIChat 抽取，浮动对话与本地工作台中栏共用。
// 一个 hook 实例 = 一份独立会话状态；两处 UI 不共享实例（后端会话列表天然互通）。
// projectId：本地工作台的「项目 → 对话」上下文——新会话（含未发送的草稿）
// 归属该项目；已有会话打开时不改归属。null = 未分组。
import { useEffect, useRef, useState } from "react";
import { api } from "../services/api";
import { useSession } from "./session";
import { refreshWorkspace, useWorkspace } from "./store";
import type { Agent, ChatMessage, Conversation } from "../types";
import type { ChatRunStatus } from "../services/chat-run";

// 异步长任务（无超时）轮询间隔：10s 一拉，进展事件实时进对话流。
const CHAT_RUN_POLL_MS = 10_000;

export function useChatSession(tid: string | null, projectId: string | null = null) {
  const detail = useWorkspace((s) => s.detail);
  const user = useSession((s) => s.user);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [context, setContext] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<string | null>(null);
  // 异步长任务：进行中 run 的进展事件（渲染成对话流尾部的进展卡）。
  const [runProgress, setRunProgress] = useState<ChatRunStatus["run"] | null>(null);
  const pollTimer = useRef<ReturnType<typeof setInterval> | null>(null);

  const agent: Agent | undefined = detail?.myAgent ?? detail?.agents.find((a) => a.ownerUserId === user?.id);

  useEffect(() => {
    if (!tid) return;
    setConversations([]);
    setActiveId(null);
    setMessages([]);
    setContext(null);
    api.chat.conversations(tid).then((c) => {
      setConversations(c);
      if (c[0]) {
        setActiveId(c[0].id);
        void loadMessages(c[0].id, c[0].context ?? null);
      }
    }).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tid]);

  async function loadMessages(cid: string, ctx?: Record<string, unknown> | null) {
    if (!tid) return;
    setActiveId(cid);
    if (ctx !== undefined) setContext(ctx);
    try {
      setMessages(await api.chat.messages(tid, cid));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  async function refreshConversations() {
    if (!tid) return;
    try { setConversations(await api.chat.conversations(tid)); } catch { /* ignore */ }
  }

  /** 新建对话：本地清空进入草稿态；首次发送时在项目下落库。 */
  function newConversation(targetProjectId: string | null = null) {
    setActiveId(null);
    setMessages([]);
    setContext(null);
    // 草稿期间记住归属：发送时通过 quick projectId 落库。
    draftProjectId.current = targetProjectId;
  }

  // 草稿会话的项目归属与工作目录（发送即落库后清空/保留在会话 context）。
  const draftProjectId = useRef<string | null>(projectId);
  const draftWorkdir = useRef<string | null>(null);

  async function send(text?: string, ctx?: Record<string, unknown>, confirm = false) {
    const content = (text ?? input).trim();
    if (!content || !tid || loading) return;
    setInput("");
    setError(null);
    setLoading(true);
    const optimistic: ChatMessage = { role: "user", content, createdAt: new Date().toISOString() };
    setMessages((m) => [...m, optimistic]);
    try {
      if (activeId) {
        const res = await api.chat.send(tid, activeId, content, ctx, confirm);
        if (res.run && !res.assistantMessage) {
          // 长任务：后台无超时执行，进入轮询模式（loading 保持，可停止）。
          setMessages((m) => [...m.filter((x) => x !== optimistic), res.userMessage]);
          startRunPolling(res.run.id, activeId);
        } else {
          setMessages((m) => [...m.filter((x) => x !== optimistic), res.userMessage, res.assistantMessage!]);
        }
      } else {
        // 草稿首条消息：合并当前草稿 context（含 workdir）再落库。
        const draftCtx = { ...(ctx ?? {}), ...(draftWorkdir.current ? { workdir: draftWorkdir.current } : {}) };
        const res = await api.chat.quick(tid, content, draftCtx, { projectId: draftProjectId.current ?? undefined, confirm });
        setActiveId(res.conversation.id);
        if (res.run && !res.assistantMessage) {
          setMessages([res.userMessage]);
          await refreshConversations();
          startRunPolling(res.run.id, res.conversation.id); // 草稿首条：setActiveId 未进本闭包，必须显式传
        } else {
          setMessages([res.userMessage, res.assistantMessage!]);
          await refreshConversations();
        }
      }
      // Actions mutate platform state; refresh the workspace so screens stay in sync.
      if (!runProgress) await refreshWorkspace();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setMessages((m) => m.filter((x) => x !== optimistic));
    } finally {
      // 异步任务未结束时 loading 继续保持（轮询在跑）；同步路径正常复位。
      if (!pollTimer.current) setLoading(false);
    }
  }

  /** 启动长任务轮询：10s 一拉，进展事件实时展示；结束把 assistant 回复落进对话。
   * cid 显式传入会话 id：草稿新会话首条消息时 setState 尚未反映到本渲染闭包，
   * 若依赖 state 里的 activeId 会拿到 null，导致任务结束后不重拉消息（回复「消失」）。 */
  function startRunPolling(runId: string, cid?: string) {
    stopRunPolling();
    setRunProgress({ id: runId, status: "running", taskType: "chat", events: [], input: "", startedAt: new Date().toISOString() });
    const tick = async () => {
      if (!tid) return;
      try {
        const status = await api.chat.runStatus(tid, runId);
        setRunProgress((prev) => (prev ? { ...status.run, events: status.run.events ?? [] } : status.run));
        if (status.run.status !== "running") {
          // 任务结束：后端已把 assistant 消息写回会话，重拉消息列表即最终态。
          stopRunPolling();
          setRunProgress(null);
          if (status.run.status === "failed") {
            setError(status.run.error || "任务执行失败");
          }
          setLoading(false);
          await refreshWorkspace();
          const target = cid ?? activeId; // 闭包内 state 可能陈旧，优先用启动时显式传入的会话 id
          if (target) await loadMessages(target, undefined);
        }
      } catch {
        // 单次轮询失败（网络抖动）静默重试，下个 tick 继续。
      }
    };
    void tick(); // 立即拉一次，再进周期。
    pollTimer.current = setInterval(tick, CHAT_RUN_POLL_MS);
  }

  function stopRunPolling() {
    if (pollTimer.current) {
      clearInterval(pollTimer.current);
      pollTimer.current = null;
    }
  }

  useEffect(() => stopRunPolling, []); // 卸载时停轮询

  async function removeConversation(cid: string) {
    if (!tid || !window.confirm("删除这条对话？")) return;
    try {
      await api.chat.remove(tid, cid);
      if (activeId === cid) newConversation(null);
      await refreshConversations();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  function cancel() {
    if (tid && activeId) api.chat.cancel(tid, activeId).catch(() => {});
  }

  // 取消长任务：后端停 ACP 会话，本地也停轮询并复位 loading（终态由下次轮询前手动拉取）。
  async function cancelRun() {
    if (tid && activeId) {
      try { await api.chat.cancel(tid, activeId); } catch { /* ignore */ }
    }
    stopRunPolling();
    setLoading(false);
    setRunProgress(null);
    if (tid && activeId) await loadMessages(activeId, undefined);
  }

  async function openConversation(c: Conversation) {
    draftProjectId.current = c.projectId ?? null;
    draftWorkdir.current = (c.context?.workdir as string | undefined) ?? null;
    await loadMessages(c.id, c.context ?? null);
  }

  /** 当前会话的工作目录（context.workdir）：右栏工作台与 Agent 产出的共同根。 */
  const workdir = activeId
    ? (conversations.find((c) => c.id === activeId)?.context?.workdir as string | undefined) ?? ""
    : draftWorkdir.current ?? "";

  /** 设置工作目录并持久化到会话 context；草稿态只存本地，发送时随 quick 落库。 */
  async function setWorkdir(dir: string) {
    draftWorkdir.current = dir || null;
    setContext((c) => ({ ...(c ?? {}), workdir: dir || undefined }));
    if (tid && activeId) {
      try {
        const updated = await api.chat.updateConversation(tid, activeId, { context: { workdir: dir || undefined } });
        setConversations((cs) => cs.map((c) => (c.id === updated.id ? updated : c)));
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    }
  }

  return {
    conversations, activeId, messages, agent,
    input, setInput, loading,
    context, setContext, error,
    runProgress,
    openConversation, newConversation, send, removeConversation, cancel, cancelRun, refreshConversations,
    setConversations, workdir, setWorkdir,
  };
}

export type ChatSession = ReturnType<typeof useChatSession>;

// Agent 对话状态钩子——自 GlobalAIChat 抽取，浮动对话与本地工作台中栏共用。
// 一个 hook 实例 = 一份独立会话状态；两处 UI 不共享实例（后端会话列表天然互通）。
// projectId：本地工作台的「项目 → 对话」上下文——新会话（含未发送的草稿）
// 归属该项目；已有会话打开时不改归属。null = 未分组。
import { useEffect, useRef, useState } from "react";
import { api } from "../services/api";
import { useSession } from "./session";
import { refreshWorkspace, useWorkspace } from "./store";
import type { Agent, ChatMessage, Conversation } from "../types";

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
        setMessages((m) => [...m.filter((x) => x !== optimistic), res.userMessage, res.assistantMessage]);
      } else {
        // 草稿首条消息：合并当前草稿 context（含 workdir）再落库。
        const draftCtx = { ...(ctx ?? {}), ...(draftWorkdir.current ? { workdir: draftWorkdir.current } : {}) };
        const res = await api.chat.quick(tid, content, draftCtx, { projectId: draftProjectId.current ?? undefined, confirm });
        setActiveId(res.conversation.id);
        setMessages([res.userMessage, res.assistantMessage]);
        await refreshConversations();
      }
      // Actions mutate platform state; refresh the workspace so screens stay in sync.
      await refreshWorkspace();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setMessages((m) => m.filter((x) => x !== optimistic));
    } finally {
      setLoading(false);
    }
  }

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
    openConversation, newConversation, send, removeConversation, cancel, refreshConversations,
    setConversations, workdir, setWorkdir,
  };
}

export type ChatSession = ReturnType<typeof useChatSession>;

// Agent 对话状态钩子——自 GlobalAIChat 抽取，浮动对话与本地工作台中栏共用。
// 一个 hook 实例 = 一份独立会话状态；两处 UI 不共享实例（后端会话列表天然互通）。
import { useEffect, useState } from "react";
import { api } from "../services/api";
import { useSession } from "./session";
import { refreshWorkspace, useWorkspace } from "./store";
import type { Agent, ChatMessage, Conversation } from "../types";

export function useChatSession(tid: string | null) {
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

  function newConversation() {
    setActiveId(null);
    setMessages([]);
    setContext(null);
  }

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
        const res = await api.chat.quick(tid, content, ctx, undefined, confirm);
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
      if (activeId === cid) newConversation();
      await refreshConversations();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  function cancel() {
    if (tid && activeId) api.chat.cancel(tid, activeId).catch(() => {});
  }

  async function openConversation(c: Conversation) {
    await loadMessages(c.id, c.context ?? null);
  }

  return {
    conversations, activeId, messages, agent,
    input, setInput, loading,
    context, setContext, error,
    openConversation, newConversation, send, removeConversation, cancel, refreshConversations,
  };
}

export type ChatSession = ReturnType<typeof useChatSession>;

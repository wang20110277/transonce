// 异步 chat（长任务模式）的共享类型：后端 chat-runs 轮询契约。
// 发送接口（send/quick）在 async 路径下 assistantMessage 为 null，
// 改返回 run 句柄；前端轮询 runStatus 拿进展与最终回复。
import type { AgentRun, ChatMessage, Conversation } from "../types";

export type ChatSendResult = {
  userMessage: ChatMessage;
  assistantMessage: ChatMessage | null;
  run?: AgentRun | null;
};

export type ChatQuickResult = {
  conversation: Conversation;
  userMessage: ChatMessage;
  assistantMessage: ChatMessage | null;
  run?: AgentRun | null;
};

export type ChatRunStatus = {
  run: AgentRun;
  assistantMessage: ChatMessage | null;
};

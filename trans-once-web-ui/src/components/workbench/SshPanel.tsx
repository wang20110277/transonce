// 工作台 SSH 远程——两个组件共享一份会话状态：
//
// - SshHostListPanel：活动栏（文件/Git 并列）的**纯主机列表**。数据源 =
//   租户「环境配置」（environments）：ip / username / password 复用环境
//   字段（密码加密列，后端解密连接），host key 指纹 pin 在
//   environments.config.sshFingerprint。点击主机名 = 登录：拨号开远程
//   交互 shell，会话渲染在右侧「SSH」页签区（onLogin 切过去）。
//   凭证缺位（没配 IP/用户名/密码）行内引导去环境配置页。
// - SshPanel：右侧页签区的**远程终端容器**（与本地 TerminalPanel 同构）：
//   顶部会话标签栏（悬停关闭=断开）+ TerminalView（mode="ssh"，帧协议与
//   本地终端完全一致，keep-alive 切回不丢屏）。hidden/visible 由所属 tab
//   门闸（隐藏时连接照活、轮询停）。
//
// 会话状态（tabs/activeSid）放在模块级 store 而非任一组件：两个组件挂载
// 在不同位置且都常驻（keep-alive），用 React state 会各持一份互不同步。
import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, Server, Terminal, X } from "lucide-react";
import { TerminalView } from "./TerminalView";
import { api } from "../../services/api";
import type { Environment } from "../../types";

type SshTermTab = { sid: string; label: string; hostId: string };

const KIND_STYLE: Record<string, string> = {
  production: "text-rose-500",
  staging: "text-amber-500",
  test: "text-emerald-500",
  dev: "text-sky-500",
};

// --- 模块级会话 store（两组件共享） ----------------------------------------

type SshStore = {
  tabs: SshTermTab[];
  activeSid: string | null;
  tid: string | null;
  setTabs: (t: SshTermTab[]) => void;
  setActiveSid: (s: string | null) => void;
  removeTab: (sid: string) => void;
  login: (env: Environment) => Promise<void>;
  close: (sid: string) => void;
  ensureRestored: boolean;
  listeners: Set<() => void>;
  notify: () => void;
};

const store: SshStore = {
  tabs: [],
  activeSid: null,
  tid: null,
  setTabs(t) {
    store.tabs = t;
    store.notify();
  },
  setActiveSid(s) {
    store.activeSid = s;
    store.notify();
  },
  removeTab(sid) {
    const rest = store.tabs.filter((t) => t.sid !== sid);
    store.tabs = rest;
    if (store.activeSid === sid) store.activeSid = rest[rest.length - 1]?.sid ?? null;
    store.notify();
  },
  async login(env) {
    const existing = store.tabs.find((t) => t.hostId === `env-${env.id}`);
    if (existing) {
      store.setActiveSid(existing.sid);
      return;
    }
    const tid = store.tid ?? "";
    if (!tid) return;
    const res = await api.workspace.sshSessionOpen(tid, `env-${env.id}`);
    store.setTabs([...store.tabs.filter((x) => x.sid !== res.info.id), { sid: res.info.id, label: env.name, hostId: `env-${env.id}` }]);
    store.setActiveSid(res.info.id);
  },
  close(sid) {
    const tid = store.tid ?? "";
    if (tid) void api.workspace.sshSessionClose(tid, sid).catch(() => {});
    store.removeTab(sid);
  },
  ensureRestored: false,
  listeners: new Set(),
  notify() {
    store.listeners.forEach((fn) => fn());
  },
};

/** 订阅 store 变化（useSyncExternalStore 的手写等价，避免 18 以下兼容顾虑）。 */
function useSshStore() {
  const [, force] = useState(0);
  useEffect(() => {
    const fn = () => force((n) => n + 1);
    store.listeners.add(fn);
    return () => {
      store.listeners.delete(fn);
    };
  }, []);
  return store;
}

// --- 活动栏：主机列表（点击即登录） ----------------------------------------

export function SshHostListPanel({ tid, onLogin }: {
  tid: string;
  /** 登录成功（或已有会话被点中）后回调：宿主切到右侧 SSH 页签看终端。 */
  onLogin: () => void;
}) {
  store.tid = tid;
  const s = useSshStore();
  const [envs, setEnvs] = useState<Environment[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busyEnv, setBusyEnv] = useState<string | null>(null);
  const tidRef = useRef(tid);
  tidRef.current = tid;

  const loadEnvs = useCallback(async () => {
    if (!tidRef.current) return;
    setLoading(true);
    setError(null);
    try {
      setEnvs(await api.environments.list(tidRef.current));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  // 挂载/切租户：拉环境列表 + 恢复活会话（重开页面接回远程 shell）。
  useEffect(() => {
    void loadEnvs();
    if (!tid) return;
    let cancelled = false;
    if (!store.ensureRestored) {
      store.ensureRestored = true;
      api.workspace.sshSessionList(tid)
        .then(({ items }) => {
          if (cancelled) return;
          const live = items.filter((x) => x.state === "running");
          if (live.length) {
            store.setTabs(live.map((x) => ({
              sid: x.id,
              label: x.hostName || x.cwd.split(":")[0] || "SSH",
              hostId: x.hostId ?? "",
            })));
          }
        })
        .catch(() => { /* 列表失败：主机列表照常可用 */ })
        .finally(() => {
          store.ensureRestored = true;
        });
    }
    return () => {
      cancelled = true;
    };
  }, [tid, loadEnvs]);

  const sessionOf = (env: Environment) => s.tabs.find((t) => t.hostId === `env-${env.id}`);

  const login = async (env: Environment) => {
    if (!tid || busyEnv) return;
    const existing = sessionOf(env);
    if (existing) {
      store.setActiveSid(existing.sid);
      onLogin();
      return;
    }
    setBusyEnv(env.id);
    setError(null);
    try {
      await store.login(env);
      onLogin();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyEnv(null);
    }
  };

  return (
    <div className="h-full min-h-0 flex flex-col">
      <div className="flex items-center gap-2 px-3 py-2 border-b text-[11px] text-muted-foreground shrink-0">
        <Server className="w-3.5 h-3.5 text-emerald-500/80" />
        <span className="font-medium text-foreground">SSH 主机</span>
        <span className="text-muted-foreground/70">· {envs.length}</span>
        <div className="flex-1" />
        {loading && <Loader2 className="w-3.5 h-3.5 animate-spin text-muted-foreground/60" />}
      </div>
      {error && <p className="px-3 py-1.5 border-b text-[11px] text-destructive shrink-0">{error}</p>}
      <div className="flex-1 min-h-0 overflow-auto">
        {!loading && !envs.length && (
          <div className="flex flex-col items-center justify-center gap-2 py-10 text-muted-foreground px-4 text-center">
            <Server className="w-7 h-7 opacity-50" />
            <p className="text-xs">还没有可登录的环境</p>
            <p className="text-[10px] text-muted-foreground/70 leading-relaxed">
              在「环境配置」页添加环境（IP / 用户名 / 密码），<br />即可在此一键 SSH 登录。
            </p>
          </div>
        )}
        <div className="divide-y">
          {envs.map((env) => {
            const session = sessionOf(env);
            const missing = !env.ip || !env.username || !env.hasPassword;
            return (
              <button
                key={env.id}
                className={`w-full flex items-center gap-2.5 px-3 py-2.5 text-left transition-colors ${
                  session ? "bg-primary/5 hover:bg-primary/10" : "hover:bg-muted/60"
                } ${missing ? "opacity-60" : ""}`}
                title={missing
                  ? "该环境缺少 IP / 用户名 / 密码，请到「环境配置」补全"
                  : `SSH 登录 ${env.username}@${env.ip}（终端在右侧 SSH 页签打开）`}
                onClick={() => (missing ? undefined : void login(env))}
                disabled={busyEnv === env.id}
              >
                {busyEnv === env.id ? (
                  <Loader2 className="w-3.5 h-3.5 shrink-0 text-emerald-500 animate-spin" />
                ) : session ? (
                  <Terminal className="w-3.5 h-3.5 shrink-0 text-emerald-500" />
                ) : (
                  <Server className={`w-3.5 h-3.5 shrink-0 ${KIND_STYLE[env.kind] ?? "text-muted-foreground/60"}`} />
                )}
                <div className="min-w-0 flex-1">
                  <p className="text-xs font-medium truncate">
                    {env.name}
                    <span className={`ml-1.5 text-[9px] uppercase ${KIND_STYLE[env.kind] ?? "text-muted-foreground/60"}`}>{env.kind}</span>
                  </p>
                  <p className="text-[10px] text-muted-foreground truncate">
                    {missing ? "缺少登录信息（IP / 用户名 / 密码）" : `${env.username}@${env.ip}`}
                  </p>
                </div>
                {session && (
                  <span className="text-[9px] text-emerald-500 border border-emerald-500/30 rounded px-1 py-0.5 shrink-0">
                    {session.sid === s.activeSid ? "在线" : "已连"}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}

// --- 右侧页签区：远程终端容器（与 TerminalPanel 同构） ----------------------

export function SshPanel({ tid, visible, hidden = false }: {
  tid: string;
  /** SSH tab 整体是否活跃（控制内部轮询）；false 时连接照活、轮询停。 */
  visible: boolean;
  /** keep-alive 隐藏（切离 SSH tab）：整个面板 DOM 保留。 */
  hidden?: boolean;
}) {
  store.tid = tid;
  const s = useSshStore();
  const tidRef = useRef(tid);
  tidRef.current = tid;
  const [connectError, setConnectError] = useState<string | null>(null);
  // 列表组件的登录错误也放进 store？简单起见：登录走列表组件的错误条，
  // 这里只承接会话断开（exit 帧由 TerminalView 处理）。

  const hasSessions = s.tabs.length > 0;

  return (
    <div hidden={hidden} className="flex-1 min-w-0 flex flex-col bg-[#0d0d12]">
      {/* 会话 tab 栏（有活会话时显示；与 TerminalPanel 同构） */}
      {hasSessions && (
        <div className="flex items-center gap-1 px-2 h-9 border-b border-zinc-800/80 text-[11px] text-zinc-400 shrink-0 overflow-x-auto">
          <Server className="w-3.5 h-3.5 text-emerald-400/80 shrink-0" />
          {s.tabs.map((t) => {
            const active = t.sid === s.activeSid;
            return (
              <div
                key={t.sid}
                title={`远程会话 ${t.sid.split(":").pop()}`}
                className={`group flex items-center gap-1 rounded px-2 py-0.5 shrink-0 border transition-colors ${
                  active
                    ? "bg-zinc-800 text-zinc-100 border-zinc-700"
                    : "text-zinc-400 hover:text-zinc-200 border-transparent hover:bg-zinc-800/50"
                }`}
              >
                <button className="truncate max-w-[120px]" onClick={() => store.setActiveSid(t.sid)}>
                  {t.label}
                </button>
                <button
                  className={`${active ? "" : "opacity-0 group-hover:opacity-100"} text-zinc-500 hover:text-rose-400 transition-opacity`}
                  title="断开远程会话"
                  onClick={() => store.close(t.sid)}
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            );
          })}
          <div className="flex-1" />
        </div>
      )}
      {connectError && <p className="px-3 py-1.5 border-b border-zinc-800/50 text-[11px] text-destructive shrink-0">{connectError}</p>}

      {/* 会话面板区：多 TerminalView 常驻，hidden 切活跃 tab（keep-alive） */}
      {!hasSessions ? (
        <div className="flex-1 flex flex-col items-center justify-center gap-3 text-zinc-500">
          <Server className="w-8 h-8" />
          <p className="text-xs">还没有远程会话</p>
          <p className="text-[11px] text-zinc-600">在左侧「SSH」面板点击主机名即可登录</p>
        </div>
      ) : (
        <div className="flex-1 min-h-0 flex">
          {s.tabs.map((t) => (
            <TerminalView
              key={t.sid}
              tid={tid}
              sid={t.sid}
              mode="ssh"
              visible={visible && t.sid === s.activeSid}
              hidden={t.sid !== s.activeSid}
              onClose={() => store.close(t.sid)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

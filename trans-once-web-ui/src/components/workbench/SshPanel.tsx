// 工作台 SSH 远程面板——环境主机列表 + 多个远程 shell 会话标签。
//
// 数据源 = 租户的「环境配置」（environments）：SSH 复用环境的
// ip / username / password（加密列，后端解密连接），host key 指纹
// pin 在 environments.config.sshFingerprint——不在本面板维护凭据，
// 环境的增删改走「环境配置」页，这里只读 + 一键登录。
//
// 布局与文件/Git 面板并列（VSCode 活动栏形态）：面板在 Studio 左侧栏
// 展示环境列表（主机名 + ip/用户徽标），点击即拨号开远程交互 shell；
// 已连接的环境出现会话徽标，再点切回该会话。会话视图与本地终端共用
// TerminalView（mode="ssh"，帧协议完全一致，keep-alive 切回不丢屏）。
//
// 凭证缺位（环境没配 ip/用户名/密码）时行内提示引导去环境配置页。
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

export function SshPanel({ tid, visible }: {
  tid: string;
  /** SSH tab 整体是否活跃（控制内部轮询）；false 时连接照活、轮询停。 */
  visible: boolean;
}) {
  const [envs, setEnvs] = useState<Environment[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tabs, setTabs] = useState<SshTermTab[]>([]);
  const [activeSid, setActiveSid] = useState<string | null>(null);
  const [busyEnv, setBusyEnv] = useState<string | null>(null);
  const tabsRef = useRef<SshTermTab[]>([]);
  tabsRef.current = tabs;
  // 环境列表的稳定镜像：会话帧回调按 sid 找环境名。
  const envsRef = useRef<Environment[]>([]);
  envsRef.current = envs;

  const loadEnvs = useCallback(async () => {
    if (!tid) return;
    setLoading(true);
    setError(null);
    try {
      setEnvs(await api.environments.list(tid));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [tid]);

  // 挂载/切租户：拉环境列表 + 恢复活会话（重开页面接回远程 shell）。
  useEffect(() => {
    void loadEnvs();
    if (!tid) return;
    let cancelled = false;
    api.workspace.sshSessionList(tid)
      .then(({ items }) => {
        if (cancelled) return;
        const live = items.filter((s) => s.state === "running");
        if (live.length) {
          const restored = live.map((s) => ({
            sid: s.id,
            label: s.hostName || s.cwd.split(":")[0] || "SSH",
            hostId: s.hostId ?? "",
          }));
          setTabs(restored);
          setActiveSid((prev) => (restored.some((t) => t.sid === prev) ? prev : null));
        }
      })
      .catch(() => { /* 列表失败：环境列表照常可用 */ });
    return () => {
      cancelled = true;
    };
  }, [tid, loadEnvs]);

  const removeTab = useCallback((sid: string) => {
    const rest = tabsRef.current.filter((t) => t.sid !== sid);
    setTabs(rest);
    setActiveSid((prev) => (prev === sid ? (rest[rest.length - 1]?.sid ?? null) : prev));
  }, []);

  const handleClose = useCallback(
    (sid: string) => {
      if (tid) void api.workspace.sshSessionClose(tid, sid).catch(() => {});
      removeTab(sid);
    },
    [tid, removeTab],
  );

  // 点击环境名 = 登录：已有该环境会话则切回，否则拨号新会话。
  const login = useCallback(async (env: Environment) => {
    if (!tid || busyEnv) return;
    const existing = tabsRef.current.find((t) => t.hostId === `env-${env.id}`);
    if (existing) {
      setActiveSid(existing.sid);
      return;
    }
    setBusyEnv(env.id);
    setError(null);
    try {
      const res = await api.workspace.sshSessionOpen(tid, `env-${env.id}`);
      const info = res.info;
      setTabs((t) => [...t.filter((x) => x.sid !== info.id), { sid: info.id, label: env.name, hostId: `env-${env.id}` }]);
      setActiveSid(info.id);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyEnv(null);
    }
  }, [tid, busyEnv]);

  const hasSessions = tabs.length > 0;
  const sessionOf = (env: Environment) => tabs.find((t) => t.hostId === `env-${env.id}`);

  return (
    <div className="flex-1 min-w-0 flex flex-col bg-[#0d0d12]">
      {/* 会话 tab 栏（有活会话时显示；与 TerminalPanel 同构） */}
      {hasSessions && (
        <div className="flex items-center gap-1 px-2 h-9 border-b border-zinc-800/80 text-[11px] text-zinc-400 shrink-0 overflow-x-auto">
          <Server className="w-3.5 h-3.5 text-emerald-400/80 shrink-0" />
          {tabs.map((t) => {
            const active = t.sid === activeSid;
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
                <button className="truncate max-w-[120px]" onClick={() => setActiveSid(t.sid)}>
                  {t.label}
                </button>
                <button
                  className={`${active ? "" : "opacity-0 group-hover:opacity-100"} text-zinc-500 hover:text-rose-400 transition-opacity`}
                  title="断开远程会话"
                  onClick={() => handleClose(t.sid)}
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            );
          })}
          <button
            className="flex items-center justify-center w-5 h-5 rounded text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800 shrink-0"
            title="查看主机列表（另选环境连接）"
            onClick={() => setActiveSid(null)}
          >
            <Server className="w-3.5 h-3.5" />
          </button>
          <div className="flex-1" />
        </div>
      )}

      {error && <p className="px-3 py-1.5 border-b border-zinc-800/50 text-[11px] text-destructive shrink-0">{error}</p>}

      {/* 主机列表（环境来源）：点击即登录 */}
      <div className={activeSid === null ? "flex-1 min-h-0 overflow-auto" : "hidden"}>
        <div className="flex items-center gap-2 px-3 py-2 border-b border-zinc-800/80 text-[11px] text-zinc-400 shrink-0 sticky top-0 bg-[#0d0d12] z-10">
          <Server className="w-3.5 h-3.5 text-emerald-400/80" />
          <span className="font-medium text-zinc-300">SSH 主机（环境配置）</span>
          <span className="text-zinc-500">· {envs.length} 台</span>
          <div className="flex-1" />
          {loading && <Loader2 className="w-3.5 h-3.5 animate-spin text-zinc-500" />}
        </div>

        {!loading && !envs.length && (
          <div className="flex flex-col items-center justify-center gap-2 py-10 text-zinc-500 px-4 text-center">
            <Server className="w-7 h-7" />
            <p className="text-xs">还没有可登录的环境</p>
            <p className="text-[10px] text-zinc-600">在「环境配置」页添加环境（IP / 用户名 / 密码），即可在此一键 SSH 登录。</p>
          </div>
        )}

        <div className="divide-y divide-zinc-800/50">
          {envs.map((env) => {
            const session = sessionOf(env);
            const missing = !env.ip || !env.username || !env.hasPassword;
            return (
              <button
                key={env.id}
                className={`w-full flex items-center gap-2.5 px-3 py-2.5 text-left transition-colors ${
                  session ? "bg-zinc-900/60 hover:bg-zinc-900" : "hover:bg-zinc-900/50"
                } ${missing ? "opacity-60" : ""}`}
                title={missing
                  ? "该环境缺少 IP / 用户名 / 密码，请到「环境配置」补全"
                  : `SSH 登录 ${env.username}@${env.ip}`}
                onClick={() => (missing ? undefined : void login(env))}
                disabled={busyEnv === env.id}
              >
                {busyEnv === env.id ? (
                  <Loader2 className="w-3.5 h-3.5 shrink-0 text-emerald-400 animate-spin" />
                ) : session ? (
                  <Terminal className="w-3.5 h-3.5 shrink-0 text-emerald-400" />
                ) : (
                  <Server className={`w-3.5 h-3.5 shrink-0 ${KIND_STYLE[env.kind] ?? "text-zinc-500"}`} />
                )}
                <div className="min-w-0 flex-1">
                  <p className="text-xs font-medium text-zinc-200 truncate">
                    {env.name}
                    <span className={`ml-1.5 text-[9px] uppercase ${KIND_STYLE[env.kind] ?? "text-zinc-600"}`}>{env.kind}</span>
                  </p>
                  <p className="text-[10px] text-zinc-500 truncate">
                    {missing
                      ? "缺少登录信息（IP / 用户名 / 密码）"
                      : `${env.username}@${env.ip}`}
                  </p>
                </div>
                {session && (
                  <span className="text-[9px] text-emerald-400 border border-emerald-500/30 rounded px-1 py-0.5 shrink-0">
                    {session.sid === activeSid ? "在线" : "已连"}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      </div>

      {/* 远程会话区：多 TerminalView 常驻，hidden 切活跃 tab（keep-alive）。
          主机列表显示时（activeSid === null）会话全部隐藏但照活。 */}
      <div className={hasSessions && activeSid !== null ? "flex-1 min-h-0 flex" : "flex-1 min-h-0 flex absolute invisible pointer-events-none"}>
        {tabs.map((t) => (
          <TerminalView
            key={t.sid}
            tid={tid}
            sid={t.sid}
            mode="ssh"
            visible={visible && t.sid === activeSid}
            hidden={t.sid !== activeSid}
            onClose={() => handleClose(t.sid)}
          />
        ))}
      </div>
    </div>
  );
}

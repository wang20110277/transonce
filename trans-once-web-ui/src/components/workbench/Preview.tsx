// 工作台预览——双模式：
//   1) 静态模式（原有）：渲染工作区 HTML 文件（原型实时确认渲染的右栏出口）。
//      安全边界（纵深防御，缺一不可）：
//      a. iframe sandbox="allow-scripts" 且不带 allow-same-origin —— opaque origin，
//         平台 cookie/localStorage/API 域全部不可达；
//      b. srcDoc 前置 CSP meta（default-src 'none'）—— 外链 script/img/beacon、
//         fetch/XHR 全封，即使浏览器 sandbox 实现有差异也有第二道闸；
//      c. 不提供「新窗口打开」—— 顶层窗口无法赋予 sandbox，blob: 会继承平台
//         origin，等于把未信任的生成代码放到平台身份下运行（评审 Critical 项）。
//   2) 运行模式（新增）：后端拉起工作目录的 dev server（npm run dev），
//      iframe 直连 http://127.0.0.1:<port>。
//      sandbox="allow-scripts allow-forms allow-popups allow-modals"（不带
//      allow-same-origin —— opaque origin 无 Origin 头，实测可过 Vite 6.4 的
//      HMR websocket 握手校验，保留「保存即刷新」）。运行的是用户自己的项目
//      代码，本机回环直连，不经过平台身份，与浏览器里 npm run dev 同级信任。
// 视口切换只改容器 className，iframe 常驻不重挂（交互状态不丢）。
import { useEffect, useRef, useState } from "react";
import { Eye, Monitor, RefreshCw, Loader2, Play, Square, Terminal, ChevronDown } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "../../services/api";
import type { DevServerStatus } from "../../types";

// 运行时叠加的 CSP：内联脚本/样式可用（原型是零依赖单文件），其余全封。
const PREVIEW_CSP = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:">`;

function withCsp(html: string): string {
  if (/<head[^>]*>/i.test(html)) {
    return html.replace(/<head([^>]*)>/i, (m) => `${m}\n    ${PREVIEW_CSP}`);
  }
  return `${PREVIEW_CSP}\n${html}`;
}

const DEV_COMMANDS = ["npm run dev", "npm start", "yarn dev", "pnpm dev"] as const;

export function Preview({
  tid,
  path,
  refreshKey,
  root,
  devActivateKey = 0,
  hidden = false,
}: {
  tid: string;
  path: string | null;
  refreshKey: number;
  root?: string;
  /** 聊天「启动并预览」激活信号（LocalWorkbench 递增）：收到即拉取 dev 状态。 */
  devActivateKey?: number;
  /** keep-alive 隐藏（tab 切走）：iframe/dev 状态全保留——运行中的预览
      应用切页签再切回不断（状态、HMR ws、路由位都在）。 */
  hidden?: boolean;
}) {
  const [html, setHtml] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [viewport, setViewport] = useState<"desktop" | "phone">("desktop");
  const [reloadTick, setReloadTick] = useState(0);
  // 运行模式：dev server 生命周期 + 端口发现轮询。
  const [dev, setDev] = useState<DevServerStatus | null>(null);
  const [devBusy, setDevBusy] = useState(false);
  const [devError, setDevError] = useState<string | null>(null);
  const [command, setCommand] = useState<string>("npm run dev");
  const [cmdOpen, setCmdOpen] = useState(false);
  const [showLog, setShowLog] = useState(false);
  const devRef = useRef<DevServerStatus | null>(null);
  devRef.current = dev;

  // root 变化（切换对话/工作目录）时复位运行状态。
  useEffect(() => {
    setDev(null);
    setDevError(null);
    setShowLog(false);
  }, [tid, root]);

  // 聊天驱动激活（「启动并预览」）：立即拉一次 dev 状态——starting 则
  // 进入轮询、running 则直接渲染（含先手动停止过再由聊天重启的场景）。
  useEffect(() => {
    if (!tid || !root || devActivateKey === 0) return;
    api.workspace.devStatus(tid, root)
      .then((s) => setDev(s))
      .catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [devActivateKey]);

  // 切走（hidden）时停 starting/running 期间的轮询定时器——回环只
  // 巡检展示状态，不驱动进程；切回来巡检自恢复（effect 依赖 hidden）。
  useEffect(() => {
    if (hidden) return;
    if (!tid || !root || !dev || (dev.status !== "starting" && dev.status !== "installing")) return;
    const timer = setInterval(() => {
      api.workspace.devStatus(tid, root)
        .then((s) => setDev(s))
        .catch(() => {});
    }, dev.status === "installing" ? 3000 : 1000);
    return () => clearInterval(timer);
  }, [tid, root, dev?.status, dev?.port, hidden]);

  // running 期间低频健康巡检（进程被手动 kill → 翻 stopped）。
  useEffect(() => {
    if (hidden) return;
    if (!tid || !root || !dev || dev.status !== "running") return;
    const timer = setInterval(() => {
      api.workspace.devStatus(tid, root)
        .then((s) => {
          if (devRef.current?.status === "running" && s.status !== "running") setDev(s);
        })
        .catch(() => {});
    }, 8000);
    return () => clearInterval(timer);
  }, [tid, root, dev?.status, hidden]);

  const startDev = () => {
    if (!tid || !root || devBusy) return;
    setDevBusy(true);
    setDevError(null);
    api.workspace.devStart(tid, root, command)
      .then((s) => setDev(s))
      .catch((e) => setDevError(e instanceof Error ? e.message : String(e)))
      .finally(() => setDevBusy(false));
  };

  const stopDev = () => {
    if (!tid || !root || devBusy) return;
    setDevBusy(true);
    setDevError(null);
    api.workspace.devStop(tid, root)
      .then((s) => setDev(s))
      .catch((e) => setDevError(e instanceof Error ? e.message : String(e)))
      .finally(() => setDevBusy(false));
  };

  // 静态模式文件加载（原有逻辑）。
  useEffect(() => {
    if (!path || dev) return;
    setLoading(true);
    setError(null);
    api.workspace.file(tid, path, root)
      .then((f) => setHtml(f.content))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
  }, [tid, path, refreshKey, root, dev]);

  const running = dev?.status === "running" && dev.port != null;
  const url = running ? `http://127.0.0.1:${dev.port}/` : null;

  return (
    <div hidden={hidden} className="flex-1 min-w-0 flex flex-col">
      <div className="px-3 py-2 border-b flex items-center gap-2 shrink-0">
        {running ? <Play className="w-3.5 h-3.5 text-emerald-500 shrink-0" /> : <Eye className="w-3.5 h-3.5 text-muted-foreground shrink-0" />}
        <p className="text-xs font-medium truncate flex-1" title={url ?? path ?? "运行"}>
          {running ? `http://127.0.0.1:${dev.port}` : path ?? "运行项目"}
          {running && <span className="text-muted-foreground font-normal">（dev server · {dev.command}）</span>}
        </p>
        <div className="flex items-center rounded-lg border p-0.5 text-xs shrink-0">
          <button
            onClick={() => setViewport("desktop")}
            className={`flex items-center gap-1 rounded-md px-2 py-1 transition-colors ${viewport === "desktop" ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}
            title="桌面视口"
          >
            <Monitor className="w-3.5 h-3.5" /> Web
          </button>
          <button
            onClick={() => setViewport("phone")}
            className={`flex items-center gap-1 rounded-md px-2 py-1 transition-colors ${viewport === "phone" ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}
            title="手机视口 390×844"
          >
            <span className="leading-none">📱</span> App
          </button>
        </div>
        {/* 运行/停止 + 刷新（运行模式刷新 = 重载 iframe；静态模式 = 重拉文件） */}
        {!running ? (
          <div className="relative flex items-center shrink-0">
            <Button
              variant="ghost" size="sm" className="h-6 px-2 text-[11px]"
              disabled={!tid || !root || devBusy || dev?.status === "starting" || dev?.status === "installing"}
              title={root ? "启动 dev server 并预览（npm run dev）" : "先在左上角选择本机工作目录"}
              onClick={startDev}
            >
              {devBusy || dev?.status === "starting" || dev?.status === "installing" ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Play className="w-3.5 h-3.5" />}
              {dev?.status === "installing" ? "装依赖中…" : dev?.status === "starting" ? "启动中…" : "运行"}
            </Button>
            <button
              className="w-5 h-5 rounded flex items-center justify-center text-muted-foreground/70 hover:text-foreground shrink-0"
              title="切换启动命令"
              onClick={() => setCmdOpen((v) => !v)}
            >
              <ChevronDown className="w-3 h-3" />
            </button>
            {cmdOpen && (
              <div className="absolute right-0 top-7 z-20 w-40 rounded-lg border bg-popover shadow-lg p-1">
                {DEV_COMMANDS.map((c) => (
                  <button
                    key={c}
                    className={`w-full text-left rounded-md px-2 py-1.5 text-xs transition-colors ${c === command ? "bg-primary/10 text-foreground font-medium" : "text-muted-foreground hover:bg-muted"}`}
                    onClick={() => { setCommand(c); setCmdOpen(false); }}
                  >
                    {c}
                  </button>
                ))}
              </div>
            )}
          </div>
        ) : (
          <Button
            variant="ghost" size="sm" className="h-6 px-2 text-[11px] text-rose-500 hover:text-rose-600 shrink-0"
            disabled={devBusy}
            title="停止 dev server"
            onClick={stopDev}
          >
            {devBusy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Square className="w-3 h-3" />}
            停止
          </Button>
        )}
        {running && (
          <Button variant="ghost" size="icon" className="h-6 w-6 shrink-0" title="查看启动日志" onClick={() => setShowLog((v) => !v)}>
            <Terminal className="w-3.5 h-3.5" />
          </Button>
        )}
        <Button variant="ghost" size="icon" className="h-6 w-6 shrink-0" title="重新加载" onClick={() => setReloadTick((t) => t + 1)}>
          <RefreshCw className="w-3.5 h-3.5" />
        </Button>
      </div>

      {/* 启动日志（可折叠） */}
      {running && showLog && <DevLog tid={tid} root={root ?? ""} />}

      {(error || devError) && (
        <div className="mx-2 my-1 text-[10px] text-destructive bg-destructive/10 rounded px-2 py-1 whitespace-pre-wrap">{devError ?? error}</div>
      )}

      {dev?.status === "starting" && (
        <div className="mx-2 my-1 text-[10px] text-muted-foreground bg-muted/50 rounded px-2 py-1 flex items-center gap-1.5">
          <Loader2 className="w-3 h-3 animate-spin shrink-0" />
          <span className="min-w-0">
            正在启动 dev server（首次冷启动可能需要十几秒）…
            {dev.reason && <span className="text-amber-600 dark:text-amber-400">（注意：{dev.reason}）</span>}
          </span>
        </div>
      )}

      {dev?.status === "installing" && (
        <div className="mx-2 my-1 text-[10px] text-muted-foreground bg-muted/50 rounded px-2 py-1 flex items-center gap-1.5">
          <Loader2 className="w-3 h-3 animate-spin shrink-0" />
          <span className="min-w-0">
            {dev.reason
              ? `${dev.reason}，正在自动安装依赖（npm install，冷装可能需要几分钟），装完自动启动…`
              : "未检测到 node_modules，正在自动安装依赖（npm install，冷装可能需要几分钟），装完自动启动…"}
          </span>
        </div>
      )}

      {running ? (
        /* 运行模式：直连本机 dev server。sandbox 不带 allow-same-origin ——
           opaque origin 无 Origin 头，可过 Vite HMR ws 校验（保留保存即刷新）。 */
        <div className={`flex-1 min-h-0 overflow-auto bg-zinc-100 dark:bg-zinc-900 flex ${viewport === "phone" ? "items-center justify-center" : ""}`}>
          <div
            className={
              viewport === "phone"
                ? "my-6 w-[390px] h-[844px] max-h-full rounded-[2.2rem] border-[10px] border-zinc-800 dark:border-zinc-700 bg-white shadow-2xl overflow-hidden shrink-0"
                : "w-full h-full bg-white"
            }
          >
            <iframe
              key={`dev-${dev.port}-${reloadTick}`}
              title={`run-${dev.port}`}
              sandbox="allow-scripts allow-forms allow-popups allow-modals allow-downloads"
              src={url ?? "about:blank"}
              className="w-full h-full"
            />
          </div>
        </div>
      ) : !root ? (
        <div className="flex-1 flex flex-col items-center justify-center gap-2 text-muted-foreground">
          <Play className="w-10 h-10 text-muted-foreground/40" />
          <p className="text-sm">选择本机工作目录后可运行项目</p>
          <p className="text-xs text-muted-foreground/70">对话区左上角「选目录」→ 指向项目根目录（含 package.json）</p>
        </div>
      ) : !path ? (
        <div className="flex-1 flex flex-col items-center justify-center gap-2 text-muted-foreground">
          <Play className="w-10 h-10 text-muted-foreground/40" />
          <p className="text-sm">点「运行」启动 dev server 预览项目</p>
          <p className="text-xs text-muted-foreground/70">或选择 HTML 文件静态预览</p>
        </div>
      ) : !path.toLowerCase().endsWith(".html") ? (
        <div className="flex-1 flex flex-col items-center justify-center gap-2 text-muted-foreground">
          <Eye className="w-10 h-10 text-muted-foreground/40" />
          <p className="text-sm">静态预览仅支持 HTML 文件</p>
          <p className="text-xs text-muted-foreground/70">{path}</p>
          <p className="text-xs text-muted-foreground/70">或点「运行」以 dev server 方式预览整个项目</p>
        </div>
      ) : (
        <div className={`flex-1 min-h-0 overflow-auto bg-zinc-100 dark:bg-zinc-900 flex ${viewport === "phone" ? "items-center justify-center" : ""}`}>
          {loading ? (
            <div className="flex-1 flex items-center justify-center text-muted-foreground">
              <Loader2 className="w-5 h-5 animate-spin" />
            </div>
          ) : (
            /* 容器随视口切换 className；iframe 常驻同一树位置（key 仅 reloadTick 控制） */
            <div
              className={
                viewport === "phone"
                  ? "my-6 w-[390px] h-[844px] max-h-full rounded-[2.2rem] border-[10px] border-zinc-800 dark:border-zinc-700 bg-white shadow-2xl overflow-hidden shrink-0"
                  : "w-full h-full bg-white"
              }
            >
              <iframe
                key={reloadTick}
                title={`preview-${path}`}
                sandbox="allow-scripts"
                srcDoc={html === null ? "" : withCsp(html)}
                className="w-full h-full"
              />
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/** dev server 启动日志面板（点「终端」图标展开）。 */
function DevLog({ tid, root }: { tid: string; root: string }) {
  const [log, setLog] = useState<string>("");
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!tid || !root) return;
    api.workspace.devLogs(tid, root)
      .then((r) => setLog(r.log || "（暂无输出）"))
      .catch(() => setLog("（日志拉取失败）"));
  }, [tid, root, tick]);
  return (
    <div className="mx-2 my-1 border rounded-md bg-zinc-950 text-zinc-200 overflow-hidden shrink-0">
      <div className="flex items-center gap-1.5 px-2 py-1 border-b border-zinc-800">
        <Terminal className="w-3 h-3 text-zinc-500" />
        <span className="text-[10px] font-mono text-zinc-400 flex-1">dev server 输出</span>
        <button className="text-[10px] text-zinc-500 hover:text-zinc-200" onClick={() => setTick((t) => t + 1)}>刷新</button>
      </div>
      <pre className="px-2 py-1.5 text-[10px] font-mono whitespace-pre-wrap max-h-40 overflow-auto">{log}</pre>
    </div>
  );
}

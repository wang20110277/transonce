// 游戏工作台插件——参考 ohmygame 的「运行 + 资源 + 编辑 + 终端」布局。
// 运行页签：后端静态游戏服务（workspace_game，入口发现 dist/ > build/web/ >
// 根 index.html）+ iframe 直连 + 变更监视提示刷新（静态服务无 HMR）；
// 资源页签：图片/音频/数据文件网格（ohmygame canvas 的轻量等价——游戏资产
// 一眼可见、点击预览）；编辑/终端复用 dev 工作台组件。
// 聊天动作：gamepreview（启动并预览）→ 切运行页签并拉状态。
import { useEffect, useMemo, useRef, useState } from "react";
import {
  Eye, FileCode2, FolderOpen, Gamepad2, Image as ImageIcon, Loader2, Music,
  Play, RefreshCw, Square, SquareTerminal, Terminal,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "../../../../services/api";
import { FileTree } from "../../FileTree";
import { Editor } from "../../Editor";
import { TerminalPanel } from "../../TerminalPanel";
import { ActivityBarButton, TabButton } from "../../host/kit";
import type { WorkbenchContext, WorkbenchPlugin } from "../../host/types";
import type { GameServerStatus } from "../../../../types";

const TAB_STORAGE_KEY = "transonce.localworkbench.game.tab";

/** 资源页签可预览的扩展名（图片/音频/文本数据）。 */
const IMAGE_EXTS = new Set(["png", "jpg", "jpeg", "gif", "webp", "svg", "bmp", "ico"]);
const AUDIO_EXTS = new Set(["mp3", "wav", "ogg", "m4a", "flac"]);
const TEXT_EXTS = new Set(["json", "txt", "csv", "xml", "tmx", "md"]);

type AssetKind = "image" | "audio" | "text" | "other";

interface AssetItem {
  path: string;
  name: string;
  kind: AssetKind;
  size: number;
}

function assetKind(name: string): AssetKind {
  const ext = name.toLowerCase().split(".").pop() ?? "";
  if (IMAGE_EXTS.has(ext)) return "image";
  if (AUDIO_EXTS.has(ext)) return "audio";
  if (TEXT_EXTS.has(ext)) return "text";
  return "other";
}

function GameWorkbenchComponent({ ctx }: { ctx: WorkbenchContext }) {
  const { tid, workdir, refreshKey, emit } = ctx;
  const [tab, setTab] = useState<"run" | "assets" | "editor" | "terminal">(() => {
    const saved = localStorage.getItem(TAB_STORAGE_KEY);
    return saved === "assets" || saved === "editor" || saved === "terminal" ? saved : "run";
  });
  // 运行页签：游戏静态服务生命周期 + 变更监视。
  const [game, setGame] = useState<GameServerStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reloadTick, setReloadTick] = useState(0);
  const [showLog, setShowLog] = useState(false);
  const [changedHint, setChangedHint] = useState(false);
  // 聊天「启动并预览」激活信号（gamepreview 动作 → +1 触发拉状态）。
  const [activateKey, setActivateKey] = useState(0);
  // 资源页签：扁平资产列表 + 选中预览。
  const [assets, setAssets] = useState<AssetItem[] | null>(null);
  const [assetPreview, setAssetPreview] = useState<AssetItem | null>(null);
  // 编辑页签：当前打开文件（复用 dev 的 Editor）。
  const [activePath, setActivePath] = useState<string | null>(null);
  const gameRef = useRef<GameServerStatus | null>(null);
  gameRef.current = game;

  // 页签选择持久化。
  useEffect(() => {
    localStorage.setItem(TAB_STORAGE_KEY, tab);
  }, [tab]);

  // 把激活信号 setter 注册进模块级桥（handleChatAction 是静态契约方法，
  // 经桥访问组件 state；卸载时清空防止悬空引用）。
  useEffect(() => {
    gameActionBridge.target = (fn) => setActivateKey(fn);
    return () => { gameActionBridge.target = null; };
  }, []);

  // 工作目录切换：复位运行/资源/编辑状态。
  useEffect(() => {
    setGame(null);
    setError(null);
    setAssets(null);
    setAssetPreview(null);
    setActivePath(null);
    setChangedHint(false);
    setShowLog(false);
  }, [tid, workdir]);

  // 聊天驱动激活（gamepreview 动作）：立即拉一次游戏服务状态。
  useEffect(() => {
    if (!tid || !workdir || activateKey === 0) return;
    api.workspace.gameStatus(tid, workdir)
      .then((s) => setGame(s))
      .catch(() => {});
    setTab("run");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activateKey]);

  // running 期间低频健康巡检 + 变更监视（mtime 扫描 → 提示刷新）。
  useEffect(() => {
    if (!tid || !workdir || !game || game.status !== "running") return;
    const timer = setInterval(() => {
      api.workspace.gameStatus(tid, workdir)
        .then((s) => {
          if (gameRef.current?.status === "running" && s.status !== "running") setGame(s);
        })
        .catch(() => {});
      api.workspace.gameChanges(tid, workdir)
        .then((c) => setChangedHint(c.changed))
        .catch(() => {});
    }, 4000);
    return () => clearInterval(timer);
  }, [tid, workdir, game?.status, game?.port]);

  const startGame = () => {
    if (!tid || !workdir || busy) return;
    setBusy(true);
    setError(null);
    setChangedHint(false);
    api.workspace.gameStart(tid, workdir)
      .then((s) => setGame(s))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setBusy(false));
  };

  const stopGame = () => {
    if (!tid || !workdir || busy) return;
    setBusy(true);
    setError(null);
    api.workspace.gameStop(tid, workdir)
      .then((s) => setGame(s))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setBusy(false));
  };

  // 资产扫描：refreshKey 变化（Agent 落盘/发布）或首次进入资源页签时重扫。
  useEffect(() => {
    if (!tid || !workdir || tab !== "assets") return;
    let cancelled = false;
    api.workspace.tree(tid, "", workdir)
      .then(async (top) => {
        if (cancelled) return;
        // 浅层两层遍历（目录 + 一层子目录）：游戏资产通常在根或 assets/ 下。
        // WorkbenchEntry 只有 name——相对路径由父目录逐层拼接。
        const items: AssetItem[] = [];
        const dirs = top.entries.filter((e) => e.type === "dir" && !e.name.startsWith("."));
        const files = top.entries.filter((e) => e.type === "file");
        for (const f of files) {
          items.push({ path: f.name, name: f.name, kind: assetKind(f.name), size: f.size ?? 0 });
        }
        for (const d of dirs.slice(0, 12)) {
          try {
            const sub = await api.workspace.tree(tid, d.name, workdir);
            for (const f of sub.entries.filter((e) => e.type === "file")) {
              items.push({ path: `${d.name}/${f.name}`, name: f.name, kind: assetKind(f.name), size: f.size ?? 0 });
            }
          } catch { /* 子目录读失败忽略 */ }
        }
        if (!cancelled) setAssets(items);
      })
      .catch(() => !cancelled && setAssets([]));
    return () => { cancelled = true; };
  }, [tid, workdir, tab, refreshKey]);

  const running = game?.status === "running" && game.port != null;
  const gameUrl = running ? `http://127.0.0.1:${game.port}/` : null;
  const entryName = game?.entryDir ? game.entryDir.split("/").pop() : null;
  const assetGroups = useMemo(() => {
    const groups: Record<AssetKind, AssetItem[]> = { image: [], audio: [], text: [], other: [] };
    for (const a of assets ?? []) groups[a.kind].push(a);
    return groups;
  }, [assets]);

  return (
    <div className="flex-1 min-h-0 flex flex-col">
      <div className="h-14 px-4 flex items-center gap-3 border-b shrink-0">
        <Gamepad2 className="w-4 h-4 text-muted-foreground shrink-0" />
        <p className="text-sm font-semibold shrink-0">游戏工作台</p>
        <div className="flex-1" />
        <div className="flex items-center rounded-lg border p-0.5 text-xs">
          <TabButton active={tab === "run"} onClick={() => setTab("run")} icon={<Play className="w-3.5 h-3.5" />} label="运行" />
          <TabButton active={tab === "assets"} onClick={() => setTab("assets")} icon={<FolderOpen className="w-3.5 h-3.5" />} label="资源" />
          <TabButton active={tab === "editor"} onClick={() => setTab("editor")} icon={<FileCode2 className="w-3.5 h-3.5" />} label="编辑" />
          <TabButton
            active={tab === "terminal"}
            onClick={() => setTab("terminal")}
            title={`终端（PTY）${workdir ? ` · ${workdir}` : " · 沙箱工作区"}`}
            icon={<SquareTerminal className="w-3.5 h-3.5" />}
            label="终端"
          />
        </div>
      </div>
      <div className="flex-1 min-h-0 flex">
        {/* 侧边活动条：文件树入口（编辑/资源共用） */}
        <div className="w-12 shrink-0 border-r flex flex-col items-center py-2 gap-2">
          <ActivityBarButton
            active={tab === "editor" || tab === "assets"}
            onClick={() => setTab(tab === "editor" ? "assets" : "editor")}
            title={tab === "editor" ? "切换到资源页签" : "切换到编辑页签"}
            icon={<FolderOpen className="w-4 h-4" />}
          />
          <div className="flex-1" />
        </div>

        {/* 运行页签（keep-alive：hidden 切走 iframe/状态全保留） */}
        <div hidden={tab !== "run"} className="flex-1 min-w-0 flex flex-col">
          <div className="px-3 py-2 border-b flex items-center gap-2 shrink-0">
            {running ? <Play className="w-3.5 h-3.5 text-emerald-500 shrink-0" /> : <Eye className="w-3.5 h-3.5 text-muted-foreground shrink-0" />}
            <p className="text-xs font-medium truncate flex-1" title={gameUrl ?? workdir ?? "运行"}>
              {running ? `http://127.0.0.1:${game.port}` : "运行游戏"}
              {running && entryName && <span className="text-muted-foreground font-normal">（入口：{entryName}/）</span>}
            </p>
            {!running ? (
              <Button
                variant="ghost" size="sm" className="h-6 px-2 text-[11px]"
                disabled={!tid || !workdir || busy}
                title={workdir ? "启动游戏静态预览服务" : "先在左上角选择本机工作目录"}
                onClick={startGame}
              >
                {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Play className="w-3.5 h-3.5" />}
                运行
              </Button>
            ) : (
              <Button
                variant="ghost" size="sm" className="h-6 px-2 text-[11px] text-rose-500 hover:text-rose-600 shrink-0"
                disabled={busy} title="停止游戏预览服务" onClick={stopGame}
              >
                {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Square className="w-3 h-3" />}
                停止
              </Button>
            )}
            {running && (
              <Button variant="ghost" size="icon" className="h-6 w-6 shrink-0" title="查看服务信息" onClick={() => setShowLog((v) => !v)}>
                <Terminal className="w-3.5 h-3.5" />
              </Button>
            )}
            <Button variant="ghost" size="icon" className="h-6 w-6 shrink-0" title="重新加载游戏" onClick={() => { setReloadTick((t) => t + 1); setChangedHint(false); }}>
              <RefreshCw className="w-3.5 h-3.5" />
            </Button>
          </div>

          {running && changedHint && (
            <div className="mx-2 my-1 text-[10px] text-amber-600 dark:text-amber-400 bg-amber-500/10 rounded px-2 py-1 flex items-center gap-1.5">
              游戏文件已变更——点右上角刷新查看最新画面。
            </div>
          )}
          {running && showLog && <GameLog tid={tid} root={workdir ?? ""} />}
          {error && (
            <div className="mx-2 my-1 text-[10px] text-destructive bg-destructive/10 rounded px-2 py-1 whitespace-pre-wrap">{error}</div>
          )}

          {running ? (
            <div className="flex-1 min-h-0 bg-zinc-100 dark:bg-zinc-900 flex items-center justify-center overflow-auto">
              <iframe
                key={`game-${game.port}-${reloadTick}`}
                title={`game-${game.port}`}
                sandbox="allow-scripts allow-pointer-lock allow-fullscreen allow-modals allow-downloads"
                src={gameUrl ?? "about:blank"}
                className="w-full h-full bg-white"
              />
            </div>
          ) : !workdir ? (
            <div className="flex-1 flex flex-col items-center justify-center gap-2 text-muted-foreground">
              <Gamepad2 className="w-10 h-10 text-muted-foreground/40" />
              <p className="text-sm">选择本机工作目录后可运行游戏</p>
              <p className="text-xs text-muted-foreground/70">对话区左上角「选目录」→ 指向游戏项目根目录</p>
            </div>
          ) : (
            <div className="flex-1 flex flex-col items-center justify-center gap-2 text-muted-foreground">
              <Play className="w-10 h-10 text-muted-foreground/40" />
              <p className="text-sm">点「运行」启动游戏预览</p>
              <p className="text-xs text-muted-foreground/70">需要 index.html（根目录 / dist/ / build/web/）</p>
            </div>
          )}
        </div>

        {/* 资源页签：资产网格 + 点击预览 */}
        <div hidden={tab !== "assets"} className="flex-1 min-w-0 flex flex-col">
          <div className="px-3 py-2 border-b flex items-center gap-2 shrink-0">
            <FolderOpen className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
            <p className="text-xs font-medium flex-1">游戏资源（图片 / 音频 / 数据）</p>
            <Button variant="ghost" size="icon" className="h-6 w-6 shrink-0" title="重新扫描" onClick={() => setAssets(null)}>
              <RefreshCw className="w-3.5 h-3.5" />
            </Button>
          </div>
          <div className="flex-1 min-h-0 overflow-auto p-3">
            {assets === null ? (
              <div className="flex items-center justify-center text-muted-foreground py-10">
                <Loader2 className="w-5 h-5 animate-spin" />
              </div>
            ) : assets.length === 0 ? (
              <div className="flex flex-col items-center justify-center gap-2 text-muted-foreground py-10">
                <ImageIcon className="w-8 h-8 text-muted-foreground/40" />
                <p className="text-sm">未发现可预览的资源文件</p>
              </div>
            ) : (
              <div className="flex flex-col gap-4">
                {(["image", "audio", "text", "other"] as AssetKind[]).map((kind) =>
                  assetGroups[kind].length > 0 ? (
                    <div key={kind}>
                      <p className="text-[11px] text-muted-foreground mb-1.5 flex items-center gap-1">
                        {kind === "image" ? <ImageIcon className="w-3 h-3" /> : kind === "audio" ? <Music className="w-3 h-3" /> : <FileCode2 className="w-3 h-3" />}
                        {kind === "image" ? "图片" : kind === "audio" ? "音频" : kind === "text" ? "数据" : "其他"}（{assetGroups[kind].length}）
                      </p>
                      <div className="grid grid-cols-[repeat(auto-fill,minmax(96px,1fr))] gap-2">
                        {assetGroups[kind].slice(0, 60).map((a) => (
                          <button
                            key={a.path}
                            className={`rounded-lg border p-1.5 flex flex-col items-center gap-1 transition-colors hover:bg-muted ${assetPreview?.path === a.path ? "border-primary" : ""}`}
                            title={`${a.path}（${a.size} 字节）`}
                            onClick={() => setAssetPreview(assetPreview?.path === a.path ? null : a)}
                          >
                            {a.kind === "image" ? (
                              <AssetImage tid={tid} path={a.path} root={workdir ?? ""} />
                            ) : (
                              <div className="w-full h-14 flex items-center justify-center bg-muted rounded">
                                {a.kind === "audio" ? <Music className="w-5 h-5 text-muted-foreground" /> : <FileCode2 className="w-5 h-5 text-muted-foreground" />}
                              </div>
                            )}
                            <span className="text-[10px] truncate w-full text-center">{a.name}</span>
                          </button>
                        ))}
                      </div>
                    </div>
                  ) : null,
                )}
              </div>
            )}
          </div>
          {assetPreview && (
            <div className="border-t p-3 shrink-0 max-h-64 overflow-auto">
              <p className="text-[11px] text-muted-foreground mb-2 truncate" title={assetPreview.path}>{assetPreview.path}</p>
              {assetPreview.kind === "image" && (
                <AssetImage tid={tid} path={assetPreview.path} root={workdir ?? ""} large />
              )}
              {assetPreview.kind === "audio" && <AssetAudio tid={tid} path={assetPreview.path} root={workdir ?? ""} />}
              {assetPreview.kind === "text" && <AssetText tid={tid} path={assetPreview.path} root={workdir ?? ""} />}
              {assetPreview.kind === "other" && (
                <p className="text-xs text-muted-foreground">该类型不支持内嵌预览——可在「编辑」页签打开。</p>
              )}
            </div>
          )}
        </div>

        {/* 编辑页签：复用 dev 的 Editor（keep-alive） */}
        <div hidden={tab !== "editor"} className="flex-1 min-w-0 flex">
          <div className="w-[260px] shrink-0 border-r flex flex-col">
            <div className="px-3 py-2 border-b shrink-0">
              <p className="text-xs font-medium">文件</p>
            </div>
            <div className="flex-1 min-h-0">
              <FileTree
                tid={tid}
                activePath={activePath}
                onOpenFile={(p) => {
                  setActivePath(p);
                  setTab("editor");
                }}
                refreshKey={refreshKey}
                onPublish={(path, isDir) => emit({ kind: "publish", path, isDir })}
                root={workdir}
              />
            </div>
          </div>
          <Editor
            hidden={false}
            tid={tid}
            path={activePath}
            onClose={() => setActivePath(null)}
            root={workdir || undefined}
          />
        </div>

        {/* 终端页签：复用 dev 的 TerminalPanel（keep-alive） */}
        <TerminalPanel hidden={tab !== "terminal"} tid={tid} root={workdir || ""} visible={tab === "terminal"} />
      </div>
    </div>
  );
}

/** 资源图片缩略图（带认证 fetch → blob URL；失败显示占位图标）。 */
function AssetImage({ tid, path, root, large = false }: { tid: string; path: string; root: string; large?: boolean }) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let objectUrl: string | null = null;
    setFailed(false);
    api.workspace.assetBlob(tid, path, root)
      .then((u) => {
        objectUrl = u;
        setUrl(u);
      })
      .catch(() => setFailed(true));
    return () => { if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [tid, path, root]);
  if (failed) {
    return (
      <div className={`flex items-center justify-center bg-muted rounded ${large ? "w-full h-40" : "w-full h-14"}`}>
        <ImageIcon className="w-5 h-5 text-muted-foreground" />
      </div>
    );
  }
  return (
    <img
      src={url ?? undefined}
      alt={path}
      className={`${large ? "max-h-52 object-contain" : "w-full h-14 object-cover"} bg-muted rounded ${url ? "" : "opacity-0"}`}
      onError={() => setFailed(true)}
    />
  );
}

/** 文本资源预览（复用文件读取接口，截断 8KB）。 */
function AssetText({ tid, path, root }: { tid: string; path: string; root: string }) {
  const [text, setText] = useState<string | null>(null);
  useEffect(() => {
    api.workspace.file(tid, path, root)
      .then((f) => setText(f.content.slice(0, 8192)))
      .catch(() => setText("（读取失败）"));
  }, [tid, path, root]);
  return (
    <pre className="text-[10px] font-mono whitespace-pre-wrap bg-muted rounded p-2 max-h-40 overflow-auto">
      {text ?? "加载中…"}
    </pre>
  );
}

/** 音频资源播放器（带认证 fetch → blob URL；媒体元素无法带 Authorization 头）。 */
function AssetAudio({ tid, path, root }: { tid: string; path: string; root: string }) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let objectUrl: string | null = null;
    setFailed(false);
    api.workspace.assetBlob(tid, path, root)
      .then((u) => {
        objectUrl = u;
        setUrl(u);
      })
      .catch(() => setFailed(true));
    return () => { if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [tid, path, root]);
  if (failed) return <p className="text-xs text-destructive">音频加载失败</p>;
  if (!url) return <p className="text-xs text-muted-foreground">加载中…</p>;
  return <audio controls src={url} className="w-full" />;
}

/** 游戏服务信息面板（点「终端」图标展开）。 */
function GameLog({ tid, root }: { tid: string; root: string }) {
  const [log, setLog] = useState<string>("");
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!tid || !root) return;
    api.workspace.gameLogs(tid, root)
      .then((r) => setLog(r.log || "（暂无信息）"))
      .catch(() => setLog("（信息拉取失败）"));
  }, [tid, root, tick]);
  return (
    <div className="mx-2 my-1 border rounded-md bg-zinc-950 text-zinc-200 overflow-hidden shrink-0">
      <div className="flex items-center gap-1.5 px-2 py-1 border-b border-zinc-800">
        <Terminal className="w-3 h-3 text-zinc-500" />
        <span className="text-[10px] font-mono text-zinc-400 flex-1">游戏预览服务</span>
        <button className="text-[10px] text-zinc-500 hover:text-zinc-200" onClick={() => setTick((t) => t + 1)}>刷新</button>
      </div>
      <pre className="px-2 py-1.5 text-[10px] font-mono whitespace-pre-wrap max-h-40 overflow-auto">{log}</pre>
    </div>
  );
}

// handleChatAction 是静态契约方法——game 工作台只消费 gamepreview 动作
// （激活信号经模块级桥传给组件实例；未挂载时不消费，交回宿主广播链）。
const gameActionBridge: { target: ((fn: (k: number) => number) => void) | null } = { target: null };

export const GameWorkbench: WorkbenchPlugin = {
  id: "game",
  label: "游戏工作台",
  description: "运行（HTML5/Godot Web 静态预览）、资源、编辑与终端——游戏项目的工作台。",
  icon: Gamepad2,
  component: GameWorkbenchComponent,
  handleChatAction: (action) => {
    if (action.kind !== "gamepreview") return false;
    const target = gameActionBridge.target;
    if (!target) return false;
    target((k) => k + 1);
    return true;
  },
};

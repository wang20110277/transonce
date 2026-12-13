// 工作台沙箱预览——渲染工作区 HTML 文件（原型实时确认渲染的右栏出口）。
// 安全边界：iframe sandbox="allow-scripts" 且不带 allow-same-origin（opaque
// origin，拿不到平台 cookie/localStorage/API 域）；外链资源不加载。
// 视口切换只改容器（iframe 不重载），桌面 ⇄ 手机(390×844) 一键切换。
import { useEffect, useState } from "react";
import { Eye, Monitor, RefreshCw, ExternalLink, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "../../services/api";

export function Preview({
  tid,
  path,
  refreshKey,
}: {
  tid: string;
  path: string | null;
  refreshKey: number;
}) {
  const [html, setHtml] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [viewport, setViewport] = useState<"desktop" | "phone">("desktop");
  const [reloadTick, setReloadTick] = useState(0);

  useEffect(() => {
    if (!path) return;
    setLoading(true);
    setError(null);
    api.workspace.file(tid, path)
      .then((f) => setHtml(f.content))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
  }, [tid, path, refreshKey]);

  if (!path) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center gap-2 text-muted-foreground">
        <Eye className="w-10 h-10 text-muted-foreground/40" />
        <p className="text-sm">选择 HTML 文件预览，或让 Agent 生成原型</p>
      </div>
    );
  }
  if (!path.toLowerCase().endsWith(".html")) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center gap-2 text-muted-foreground">
        <Eye className="w-10 h-10 text-muted-foreground/40" />
        <p className="text-sm">预览仅支持 HTML 文件</p>
        <p className="text-xs text-muted-foreground/70">{path}</p>
      </div>
    );
  }

  const openExternal = () => {
    if (html === null) return;
    // blob: 新窗口 + 同参 sandbox（新窗口不受本页 CSP 约束，靠 sandbox 属性兜底）
    const blob = new Blob([html], { type: "text/html" });
    const url = URL.createObjectURL(blob);
    window.open(url, "_blank", "noopener,sandbox");
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  };

  return (
    <div className="flex-1 min-w-0 flex flex-col">
      <div className="px-3 py-2 border-b flex items-center gap-2 shrink-0">
        <Eye className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
        <p className="text-xs font-medium truncate flex-1" title={path}>{path}</p>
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
        <Button variant="ghost" size="icon" className="h-6 w-6 shrink-0" title="新窗口打开" onClick={openExternal}>
          <ExternalLink className="w-3.5 h-3.5" />
        </Button>
        <Button variant="ghost" size="icon" className="h-6 w-6 shrink-0" title="重新加载" onClick={() => setReloadTick((t) => t + 1)}>
          <RefreshCw className="w-3.5 h-3.5" />
        </Button>
      </div>

      {error && <div className="mx-3 my-1 text-[11px] text-destructive bg-destructive/10 rounded px-2 py-1">{error}</div>}

      <div className={`flex-1 min-h-0 overflow-auto bg-zinc-100 dark:bg-zinc-900 flex ${viewport === "phone" ? "items-center justify-center" : ""}`}>
        {loading ? (
          <div className="flex-1 flex items-center justify-center text-muted-foreground">
            <Loader2 className="w-5 h-5 animate-spin" />
          </div>
        ) : viewport === "phone" ? (
          <div className="my-6 w-[390px] h-[844px] max-h-full rounded-[2.2rem] border-[10px] border-zinc-800 dark:border-zinc-700 bg-white shadow-2xl overflow-hidden shrink-0">
            <iframe key={`${reloadTick}`} title={`preview-${path}`} sandbox="allow-scripts" srcDoc={html ?? ""} className="w-full h-full" />
          </div>
        ) : (
          <iframe key={`${reloadTick}`} title={`preview-${path}`} sandbox="allow-scripts" srcDoc={html ?? ""} className="w-full h-full bg-white" />
        )}
      </div>
    </div>
  );
}

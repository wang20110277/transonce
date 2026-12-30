// 业务工作台文件目录树——懒加载（展开即拉一层），展示工作目录下**全部**
// 文件与文件夹（不按类型过滤；.git 仍隐藏）。与 dev FileTree 的差异：
// 类型着色图标 + 顶部搜索过滤 + 上传入口（multipart /workspace/raw）。
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import {
  ChevronRight, FolderOpen, Folder, Files, RefreshCw, Plus, FolderPlus,
  Pencil, Trash2, Upload, Search, PanelLeftClose,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "../../../../services/api";
import type { WorkbenchEntry } from "../../../../types";
import { KIND_COLOR, KIND_ICON, kindOf } from "./fileTypes";

type InlineInput =
  | { mode: "new-file" | "new-dir"; dir: string }
  | { mode: "rename"; dir: string; target: string; original: string };

export function BusinessFileExplorer({
  tid,
  root,
  activePath,
  onOpenFile,
  onCollapse,
  refreshKey,
}: {
  tid: string;
  /** 对话工作目录（本机绝对路径）；空 = 沙箱工作区根。 */
  root: string | null;
  activePath: string | null;
  onOpenFile: (path: string) => void;
  onCollapse: () => void;
  refreshKey: number;
}) {
  const [entriesByDir, setEntriesByDir] = useState<Record<string, WorkbenchEntry[]>>({});
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [inline, setInline] = useState<InlineInput | null>(null);
  const [draft, setDraft] = useState("");
  const [filter, setFilter] = useState("");
  const uploadInput = useRef<HTMLInputElement>(null);
  const uploadDir = useRef("");
  const chooseFiles = (dir: string) => {
    uploadDir.current = dir;
    uploadInput.current?.click();
  };

  const join = (dir: string, name: string) => (dir ? `${dir}/${name}` : name);

  const loadDir = useCallback(
    async (dir: string) => {
      try {
        const r = await api.workspace.tree(tid, dir, root || undefined);
        setEntriesByDir((m) => ({ ...m, [dir]: r.entries.filter((e) => e.name !== ".git") }));
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    },
    [tid, root],
  );

  const reloadVisible = useCallback(() => {
    setEntriesByDir((m) => {
      Object.keys(m).forEach((d) => void loadDir(d));
      return m;
    });
  }, [loadDir]);

  useEffect(() => {
    setEntriesByDir({});
    setExpanded(new Set());
    setFilter("");
    void loadDir("");
  }, [tid, refreshKey, loadDir]);

  const toggle = (path: string) => {
    setExpanded((s) => {
      const next = new Set(s);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
    if (!entriesByDir[path]) void loadDir(path);
  };

  const guard = async (fn: () => Promise<unknown>) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const commitInline = () => {
    if (!inline) return;
    const name = draft.trim();
    if (!name) { setInline(null); return; }
    if (inline.mode === "rename") {
      void guard(async () => {
        await api.workspace.renameEntry(tid, inline.target, name, root || undefined);
        setInline(null);
        reloadVisible();
      });
    } else {
      void guard(async () => {
        await api.workspace.createEntry(tid, inline.dir, name, inline.mode === "new-dir" ? "dir" : "file", root || undefined);
        setExpanded((s) => new Set(s).add(inline.dir));
        setInline(null);
        reloadVisible();
      });
    }
  };

  const removeEntry = (path: string) => {
    if (!window.confirm(`删除「${path}」？目录将递归删除。`)) return;
    void guard(async () => {
      await api.workspace.removeEntry(tid, path, root || undefined);
      reloadVisible();
    });
  };

  /** 上传文件到指定目录（multipart 二进制写；保留原始文件名）。 */
  const uploadFiles = (dir: string, files: FileList) => {
    void guard(async () => {
      for (const f of Array.from(files)) {
        const dest = join(dir, f.name);
        await api.workspace.rawUpload(tid, dest, f, root || undefined);
      }
      reloadVisible();
    });
  };

  const renderInlineInput = (key: string, placeholder: string) => (
    <input
      key={key}
      autoFocus
      value={draft}
      onChange={(e) => setDraft(e.target.value)}
      onKeyDown={(e) => {
        if (e.key === "Enter") { e.preventDefault(); commitInline(); }
        if (e.key === "Escape") { e.preventDefault(); setInline(null); }
      }}
      onBlur={commitInline}
      placeholder={placeholder}
      className="w-full rounded-md border bg-background px-2 py-1 text-xs outline-none focus:ring-1 focus:ring-ring my-0.5"
    />
  );

  const matchFilter = (name: string) => !filter || name.toLowerCase().includes(filter.toLowerCase());

  const renderDir = (dir: string, depth: number): ReactNode =>
    (entriesByDir[dir] ?? []).map((e) => {
      const path = join(dir, e.name);
      const isDir = e.type === "dir";
      const open = expanded.has(path);
      // 搜索过滤：目录名不匹配时仍展开检查子级（有匹配子级则保留目录行）。
      if (!matchFilter(e.name) && !isDir) return null;

      if (inline && inline.mode === "rename" && inline.target === path) {
        return <div key={path} style={{ paddingLeft: depth * 14 + 8 }}>{renderInlineInput(path, e.name)}</div>;
      }

      const Icon = isDir ? (open ? FolderOpen : Folder) : KIND_ICON[kindOf(e.name)];
      const color = isDir ? "text-sky-500" : KIND_COLOR[kindOf(e.name)];

      return (
        <div key={path}>
          <div
            onClick={() => (isDir ? toggle(path) : onOpenFile(path))}
            className={`group flex items-center gap-1 rounded-md px-1.5 py-1 text-xs cursor-pointer transition-colors ${!isDir && activePath === path ? "bg-primary/10 text-foreground" : "hover:bg-muted text-muted-foreground hover:text-foreground"}`}
            style={{ paddingLeft: depth * 14 + 6 }}
          >
            {isDir ? (
              <ChevronRight className={`w-3 h-3 shrink-0 transition-transform ${open ? "rotate-90" : ""}`} />
            ) : (
              <span className="w-3 shrink-0" />
            )}
            <Icon className={`w-3.5 h-3.5 shrink-0 ${color}`} />
            <span className="flex-1 truncate">{e.name}</span>
            <span className="hidden group-hover:flex items-center shrink-0">
              {isDir && (
                <Button variant="ghost" size="icon" className="h-5 w-5" title="上传文件到此目录" disabled={busy}
                        onClick={(ev) => { ev.stopPropagation(); chooseFiles(path); }}>
                  <Upload className="w-3 h-3" />
                </Button>
              )}
              <Button variant="ghost" size="icon" className="h-5 w-5" title="重命名" disabled={busy}
                      onClick={(ev) => { ev.stopPropagation(); setDraft(e.name); setInline({ mode: "rename", dir, target: path, original: e.name }); }}>
                <Pencil className="w-3 h-3" />
              </Button>
              <Button variant="ghost" size="icon" className="h-5 w-5 text-rose-500 hover:text-rose-600" title="删除" disabled={busy}
                      onClick={(ev) => { ev.stopPropagation(); removeEntry(path); }}>
                <Trash2 className="w-3 h-3" />
              </Button>
            </span>
          </div>
          {isDir && open && (
            <div>
              {inline && (inline.mode === "new-file" || inline.mode === "new-dir") && inline.dir === path && (
                <div style={{ paddingLeft: (depth + 1) * 14 + 8 }}>
                  {renderInlineInput(`new-${path}`, inline.mode === "new-file" ? "文件名…" : "文件夹名…")}
                </div>
              )}
              {renderDir(path, depth + 1)}
              {!(entriesByDir[path]?.length) && !(inline && inline.dir === path) && (
                <p className="text-[10px] text-muted-foreground/60 py-1" style={{ paddingLeft: (depth + 1) * 14 + 10 }}>（空）</p>
              )}
            </div>
          )}
        </div>
      );
    });

  return (
    <div className="h-full flex flex-col bg-card">
      <div className="h-9 px-3 flex items-center gap-1.5 border-b shrink-0">
        <Files className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
        <span className="text-[11px] font-medium text-muted-foreground">文件</span>
        <div className="flex-1" />
        <Button variant="ghost" size="icon" className="h-6 w-6" title="新建文件（在根目录）" disabled={busy}
                onClick={() => { setDraft(""); setInline({ mode: "new-file", dir: "" }); }}>
          <Plus className="w-3.5 h-3.5" />
        </Button>
        <Button variant="ghost" size="icon" className="h-6 w-6" title="新建文件夹（在根目录）" disabled={busy}
                onClick={() => { setDraft(""); setInline({ mode: "new-dir", dir: "" }); }}>
          <FolderPlus className="w-3.5 h-3.5" />
        </Button>
        <Button variant="ghost" size="icon" className="h-6 w-6" title="上传文件（到根目录）" disabled={busy} onClick={() => chooseFiles("")}>
          <Upload className="w-3.5 h-3.5" />
        </Button>
        <input ref={uploadInput} type="file" multiple className="hidden"
          onChange={(ev) => {
            if (ev.target.files?.length) uploadFiles(uploadDir.current, ev.target.files);
            ev.target.value = "";
          }}
        />
        <Button variant="ghost" size="icon" className="h-6 w-6" title="刷新" onClick={reloadVisible}>
          <RefreshCw className="w-3.5 h-3.5" />
        </Button>
        <Button variant="ghost" size="icon" className="h-6 w-6" title="折叠文件目录" aria-label="折叠文件目录" onClick={onCollapse}>
          <PanelLeftClose className="w-3.5 h-3.5" />
        </Button>
      </div>
      <div className="px-2 py-1.5 border-b shrink-0">
        <div className="flex items-center gap-1.5 rounded-md bg-muted/50 px-2 py-1">
          <Search className="w-3 h-3 text-muted-foreground shrink-0" />
          <input
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder="搜索文件…"
            className="w-full bg-transparent text-[11px] outline-none placeholder:text-muted-foreground/60"
          />
        </div>
      </div>
      {root && (
        <div className="px-3 py-1.5 border-b bg-muted/30 flex items-center gap-1.5 shrink-0" title={`工作目录：${root}`}>
          <FolderOpen className="w-3 h-3 text-sky-500 shrink-0" />
          <span className="text-[10px] text-muted-foreground truncate">{root}/</span>
        </div>
      )}
      {error && <div className="mx-2 my-1 text-[10px] text-destructive bg-destructive/10 rounded px-2 py-1">{error}</div>}
      <div className="flex-1 overflow-auto px-2 py-2">
        {inline && (inline.mode === "new-file" || inline.mode === "new-dir") && inline.dir === "" && (
          renderInlineInput("new-root", inline.mode === "new-file" ? "文件名…" : "文件夹名…")
        )}
        {renderDir("", 0)}
      </div>
    </div>
  );
}

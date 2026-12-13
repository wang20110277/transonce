// 工作台文件树——懒加载（展开即拉一层）+ git 状态着色 + 行内条目操作。
// 目录路径 = 相对工作区根的 "/" 连接串（"" 为根）。.git 目录不显示。
import { useCallback, useEffect, useState, type ReactNode } from "react";
import {
  ChevronRight, File as FileIcon, FolderOpen, Folder, GitBranch, RefreshCw,
  Plus, FolderPlus, Pencil, Trash2, Upload,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "../../services/api";
import type { WorkbenchEntry, WorkbenchGitStatus } from "../../types";

const STATUS_DOT: Record<string, string> = {
  staged: "bg-emerald-500",
  modified: "bg-amber-500",
  untracked: "bg-sky-500",
};
const STATUS_TITLE: Record<string, string> = {
  staged: "已暂存",
  modified: "已修改",
  untracked: "未跟踪",
};

type InlineInput =
  | { mode: "new-file" | "new-dir"; dir: string }
  | { mode: "rename"; dir: string; target: string; original: string };

export function FileTree({
  tid,
  activePath,
  onOpenFile,
  refreshKey,
  onPublish,
}: {
  tid: string;
  activePath: string | null;
  onOpenFile: (path: string) => void;
  refreshKey: number;
  onPublish?: (path: string, isDir: boolean) => void;
}) {
  const [entriesByDir, setEntriesByDir] = useState<Record<string, WorkbenchEntry[]>>({});
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [git, setGit] = useState<WorkbenchGitStatus>({ branch: null, entries: {} });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [inline, setInline] = useState<InlineInput | null>(null);
  const [draft, setDraft] = useState("");

  const join = (dir: string, name: string) => (dir ? `${dir}/${name}` : name);

  const loadDir = useCallback(
    async (dir: string) => {
      try {
        const r = await api.workspace.tree(tid, dir);
        setEntriesByDir((m) => ({ ...m, [dir]: r.entries.filter((e) => e.name !== ".git") }));
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    },
    [tid],
  );

  const refreshGit = useCallback(() => {
    api.workspace.gitStatus(tid).then(setGit).catch(() => {});
  }, [tid]);

  const reloadVisible = useCallback(() => {
    setEntriesByDir((m) => {
      Object.keys(m).forEach((d) => void loadDir(d));
      return m;
    });
    refreshGit();
  }, [loadDir, refreshGit]);

  useEffect(() => {
    setEntriesByDir({});
    setExpanded(new Set());
    void loadDir("");
    refreshGit();
  }, [tid, refreshKey, loadDir, refreshGit]);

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
        await api.workspace.renameEntry(tid, inline.target, name);
        setInline(null);
        reloadVisible();
      });
    } else {
      void guard(async () => {
        await api.workspace.createEntry(tid, inline.dir, name, inline.mode === "new-dir" ? "dir" : "file");
        setExpanded((s) => new Set(s).add(inline.dir));
        setInline(null);
        reloadVisible();
      });
    }
  };

  const removeEntry = (path: string) => {
    if (!window.confirm(`删除「${path}」？目录将递归删除。`)) return;
    void guard(async () => {
      await api.workspace.removeEntry(tid, path);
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

  const renderDir = (dir: string, depth: number): ReactNode =>
    (entriesByDir[dir] ?? []).map((e) => {
      const path = join(dir, e.name);
      const status = git.entries[path];
      const isDir = e.type === "dir";
      const open = expanded.has(path);

      if (inline && inline.mode === "rename" && inline.target === path) {
        return <div key={path} style={{ paddingLeft: depth * 14 + 8 }}>{renderInlineInput(path, e.name)}</div>;
      }

      const actions = isDir ? (
        <>
          <Button variant="ghost" size="icon" className="h-5 w-5" title="新建文件" disabled={busy}
                  onClick={(ev) => { ev.stopPropagation(); setDraft(""); setInline({ mode: "new-file", dir: path }); }}>
            <Plus className="w-3 h-3" />
          </Button>
          <Button variant="ghost" size="icon" className="h-5 w-5" title="新建文件夹" disabled={busy}
                  onClick={(ev) => { ev.stopPropagation(); setDraft(""); setInline({ mode: "new-dir", dir: path }); }}>
            <FolderPlus className="w-3 h-3" />
          </Button>
          {onPublish && (
            <Button variant="ghost" size="icon" className="h-5 w-5" title="上传到远程制品仓" disabled={busy}
                    onClick={(ev) => { ev.stopPropagation(); onPublish(path, true); }}>
              <Upload className="w-3 h-3" />
            </Button>
          )}
        </>
      ) : (
        <>
          {onPublish && (
            <Button variant="ghost" size="icon" className="h-5 w-5" title="上传到远程制品仓" disabled={busy}
                    onClick={(ev) => { ev.stopPropagation(); onPublish(path, false); }}>
              <Upload className="w-3 h-3" />
            </Button>
          )}
        </>
      );

      return (
        <div key={path}>
          <div
            onClick={() => (isDir ? toggle(path) : onOpenFile(path))}
            className={`group flex items-center gap-1 rounded-md px-1.5 py-1 text-xs cursor-pointer transition-colors ${!isDir && activePath === path ? "bg-primary/10 text-foreground" : "hover:bg-muted text-muted-foreground hover:text-foreground"}`}
            style={{ paddingLeft: depth * 14 + 6 }}
          >
            {isDir ? (
              <>
                <ChevronRight className={`w-3 h-3 shrink-0 transition-transform ${open ? "rotate-90" : ""}`} />
                {open ? <FolderOpen className="w-3.5 h-3.5 shrink-0 text-sky-500" /> : <Folder className="w-3.5 h-3.5 shrink-0 text-sky-500" />}
              </>
            ) : (
              <>
                <span className="w-3 shrink-0" />
                <FileIcon className="w-3.5 h-3.5 shrink-0" />
              </>
            )}
            <span className="flex-1 truncate">{e.name}</span>
            {status && <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${STATUS_DOT[status]}`} title={STATUS_TITLE[status]} />}
            <span className="hidden group-hover:flex items-center shrink-0">
              {actions}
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
      <div className="px-3 py-2 border-b flex items-center gap-1.5 shrink-0">
        <GitBranch className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
        {git.branch ? (
          <span className="text-[11px] font-medium truncate">{git.branch}</span>
        ) : (
          <span className="text-[11px] text-muted-foreground">非 git 仓库</span>
        )}
        <div className="flex-1" />
        <Button variant="ghost" size="icon" className="h-6 w-6" title="刷新" onClick={reloadVisible}>
          <RefreshCw className="w-3.5 h-3.5" />
        </Button>
      </div>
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

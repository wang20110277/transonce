// 工作台文件树——懒加载（展开即拉一层）+ git 状态着色 + 行内条目操作。
// 目录路径 = 相对工作区根的 "/" 连接串（"" 为根）。.git 目录不显示。
// root：对话的工作目录（相对工作区根）——设置后树以该目录为根显示，
// 列目录 API 传真实路径，回调仍回传真实路径（编辑器/预览直接可用）。
import { useCallback, useEffect, useState, type ReactNode } from "react";
import {
  ChevronRight, File as FileIcon, FolderOpen, Folder, GitBranch, Files, RefreshCw,
  Plus, FolderPlus, Pencil, Trash2, Upload, History,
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
  onFileHistory,
  root = "",
}: {
  tid: string;
  activePath: string | null;
  onOpenFile: (path: string) => void;
  refreshKey: number;
  onPublish?: (path: string, isDir: boolean) => void;
  /** 查看文件的提交历史（Git 面板文件历史视图）；未提供则不显示入口。 */
  onFileHistory?: (path: string) => void;
  /** 对话工作目录（本机绝对路径）；空 = 沙箱工作区根。树以它为根，
      内部路径 = 相对该目录的 "/" 连接串，API 调用时带 root 锚定。 */
  root?: string;
}) {
  const [entriesByDir, setEntriesByDir] = useState<Record<string, WorkbenchEntry[]>>({});
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [git, setGit] = useState<WorkbenchGitStatus>({ branch: null, entries: {} });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [inline, setInline] = useState<InlineInput | null>(null);
  const [draft, setDraft] = useState("");
  // 拖拽状态：dragging = 被拖条目路径；dropTarget = 悬停目标目录（高亮用）。
  const [dragging, setDragging] = useState<string | null>(null);
  const [dropTarget, setDropTarget] = useState<string | null>(null);

  const join = (dir: string, name: string) => (dir ? `${dir}/${name}` : name);
  const parentDirOf = (p: string) => (p.includes("/") ? p.slice(0, p.lastIndexOf("/")) : "");

  /** 拖拽到目标目录：调 move API 后刷新可见层（含 git 状态）。 */
  const moveTo = (src: string, destDir: string) => {
    if (src === "") return; // 根不可拖
    // 同目录（原地）后端幂等成功；目录拖入自身内部后端会拒绝并提示。
    void guard(async () => {
      await api.workspace.moveEntry(tid, src, destDir, root || undefined);
      // 刷新源与目标父目录两层（源可能整体消失/移动）。
      reloadVisible();
      setExpanded((s) => new Set(s).add(destDir));
    });
  };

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

  const refreshGit = useCallback(() => {
    api.workspace.gitStatus(tid, root || undefined).then(setGit).catch(() => {});
  }, [tid, root]);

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
          {onFileHistory && (
            <Button variant="ghost" size="icon" className="h-5 w-5" title="查看此文件的提交历史（含两版本比较）" disabled={busy}
                    onClick={(ev) => { ev.stopPropagation(); onFileHistory(path); }}>
              <History className="w-3 h-3" />
            </Button>
          )}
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
            draggable
            onDragStart={(ev) => {
              setDragging(path);
              ev.dataTransfer.effectAllowed = "move";
              ev.dataTransfer.setData("text/plain", path);
            }}
            onDragEnd={() => { setDragging(null); setDropTarget(null); }}
            onDragOver={(ev) => {
              if (!dragging) return;
              ev.preventDefault();
              // 目录行：目标高亮；文件行：仅阻止默认（不允许落在文件上），
              // 不冒泡到根容器——拖到文件上什么也不发生。
              if (isDir && dragging !== path && !dragging.startsWith(`${path}/`)) {
                ev.dataTransfer.dropEffect = "move";
                setDropTarget(path);
              } else {
                ev.dataTransfer.dropEffect = "none";
                ev.stopPropagation();
              }
            }}
            onDragLeave={() => { if (dropTarget === path) setDropTarget(null); }}
            onDrop={(ev) => {
              ev.preventDefault();
              ev.stopPropagation();
              if (!isDir || !dragging || dragging === path || dragging.startsWith(`${path}/`)) return;
              setDropTarget(null);
              moveTo(dragging, path);
            }}
            className={`group flex items-center gap-1 rounded-md px-1.5 py-1 text-xs cursor-pointer transition-colors ${!isDir && activePath === path ? "bg-primary/10 text-foreground" : "hover:bg-muted text-muted-foreground hover:text-foreground"} ${dropTarget === path ? "ring-1 ring-primary bg-primary/10" : ""} ${dragging === path ? "opacity-40" : ""}`}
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
        <Files className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
        <span className="text-[11px] font-medium text-muted-foreground">资源管理器</span>
        <div className="flex-1" />
        {/* 根目录新建入口：目录行有悬停按钮，根没有“行”，在此常驻提供 */}
        <Button
          variant="ghost" size="icon" className="h-6 w-6" title="新建文件（在当前根目录）" disabled={busy}
          onClick={() => { setDraft(""); setInline({ mode: "new-file", dir: "" }); }}
        >
          <Plus className="w-3.5 h-3.5" />
        </Button>
        <Button
          variant="ghost" size="icon" className="h-6 w-6" title="新建文件夹（在当前根目录）" disabled={busy}
          onClick={() => { setDraft(""); setInline({ mode: "new-dir", dir: "" }); }}
        >
          <FolderPlus className="w-3.5 h-3.5" />
        </Button>
        <Button variant="ghost" size="icon" className="h-6 w-6" title="刷新" onClick={reloadVisible}>
          <RefreshCw className="w-3.5 h-3.5" />
        </Button>
      </div>
      {root && (
        <div className="px-3 py-1.5 border-b bg-muted/30 flex items-center gap-1.5 shrink-0" title={`工作目录：${root}`}>
          <FolderOpen className="w-3 h-3 text-sky-500 shrink-0" />
          <span className="text-[10px] text-muted-foreground truncate">{root}/</span>
        </div>
      )}
      {error && <div className="mx-2 my-1 text-[10px] text-destructive bg-destructive/10 rounded px-2 py-1">{error}</div>}
      <div
        className="flex-1 overflow-auto px-2 py-2"
        onDragOver={(ev) => {
          if (!dragging) return;
          // 仅当不在任何目录行上时落到根（目录行自己的 dragOver 已 preventDefault 并 setDropTarget）。
          ev.preventDefault();
          ev.dataTransfer.dropEffect = "move";
        }}
        onDrop={(ev) => {
          if (!dragging) return;
          ev.preventDefault();
          moveTo(dragging, "");
        }}
      >
        {inline && (inline.mode === "new-file" || inline.mode === "new-dir") && inline.dir === "" && (
          renderInlineInput("new-root", inline.mode === "new-file" ? "文件名…" : "文件夹名…")
        )}
        {renderDir("", 0)}
      </div>
    </div>
  );
}

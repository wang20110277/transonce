// 业务工作台文件首页——未打开文件时的目录内容视图（列表/网格双模式 +
// 排序 + 快速创建）。与左侧目录树联动：同一数据源（懒加载一层），双击进编辑器。
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ChevronRight, Folder, FolderPlus, LayoutGrid, List, Loader2, Plus,
  ArrowUpDown, FilePlus2, Upload,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "../../../../services/api";
import type { WorkbenchEntry } from "../../../../types";
import { KIND_COLOR, KIND_ICON, KIND_LABEL, formatSize, formatTime, kindOf } from "./fileTypes";

type SortKey = "name" | "modified" | "size" | "kind";

export function FileManager({
  tid,
  root,
  onOpenFile,
  onOpenDir,
  refreshKey,
}: {
  tid: string;
  /** 当前浏览目录（相对工作区根；"" = 根）。 */
  root: string | null;
  onOpenFile: (path: string) => void;
  onOpenDir: (path: string) => void;
  refreshKey: number;
}) {
  const [entries, setEntries] = useState<WorkbenchEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<"list" | "grid">("list");
  const [sortKey, setSortKey] = useState<SortKey>("name");
  const [sortAsc, setSortAsc] = useState(true);
  const uploadInput = useRef<HTMLInputElement>(null);
  const [creating, setCreating] = useState(false);
  const [draftName, setDraftName] = useState("");

  const load = useCallback(() => {
    api.workspace.tree(tid, "", root || undefined)
      .then((r) => setEntries(r.entries.filter((e) => e.name !== ".git")))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [tid, root]);

  useEffect(load, [tid, refreshKey, load]);

  const sorted = useMemo(() => {
    const list = [...(entries ?? [])];
    const dir = sortAsc ? 1 : -1;
    list.sort((a, b) => {
      if (a.type !== b.type) return a.type === "dir" ? -1 : 1; // 目录永远在前
      switch (sortKey) {
        case "modified": return dir * (a.modified.localeCompare(b.modified));
        case "size": return dir * ((a.size ?? 0) - (b.size ?? 0));
        case "kind": return dir * kindOf(a.name).localeCompare(kindOf(b.name));
        default: return dir * a.name.localeCompare(b.name, "zh-CN");
      }
    });
    return list;
  }, [entries, sortKey, sortAsc]);

  const create = (type: "file" | "dir") => {
    const name = draftName.trim();
    if (!name) { setCreating(false); return; }
    api.workspace.createEntry(tid, "", name, type, root || undefined)
      .then(() => { setCreating(false); setDraftName(""); load(); })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  };

  const toggleSort = (key: SortKey) => {
    if (sortKey === key) setSortAsc((v) => !v);
    else { setSortKey(key); setSortAsc(true); }
  };

  if (entries === null && !error) {
    return (
      <div className="flex-1 flex items-center justify-center text-muted-foreground">
        <Loader2 className="w-5 h-5 animate-spin" />
      </div>
    );
  }

  return (
    <div className="flex-1 min-h-0 flex flex-col">
      {/* 工具行：面包屑 + 视图切换 + 排序 + 新建 + 上传（与 dev 头部同高 h-9） */}
      <div className="h-9 px-3 flex items-center gap-2 border-b shrink-0">
        <button className="text-xs text-muted-foreground hover:text-foreground flex items-center gap-0.5 min-w-0" title="工作区根目录" onClick={() => onOpenDir("")}>
          文件
        </button>
        {root && (
          <>
            <ChevronRight className="w-3 h-3 text-muted-foreground/50 shrink-0" />
            <span className="text-xs font-medium truncate" title={root}>{root.split("/").pop() || root}</span>
          </>
        )}
        <div className="flex-1" />
        <div className="flex items-center rounded-lg border p-0.5">
          <Button variant="ghost" size="icon" className={`h-6 w-6 ${view === "list" ? "bg-muted" : ""}`} title="列表视图" onClick={() => setView("list")}>
            <List className="w-3.5 h-3.5" />
          </Button>
          <Button variant="ghost" size="icon" className={`h-6 w-6 ${view === "grid" ? "bg-muted" : ""}`} title="网格视图" onClick={() => setView("grid")}>
            <LayoutGrid className="w-3.5 h-3.5" />
          </Button>
        </div>
        <Button variant="ghost" size="sm" className="h-7 px-2 text-[11px]" title="按修改时间排序" onClick={() => toggleSort("modified")}>
          <ArrowUpDown className="w-3.5 h-3.5" />
          {sortKey === "modified" ? (sortAsc ? "最早" : "最新") : "排序"}
        </Button>
        <Button variant="ghost" size="sm" className="h-7 px-2 text-[11px]" onClick={() => uploadInput.current?.click()}>
          <Upload className="size-3.5" /> 上传
        </Button>
        <input ref={uploadInput}
            type="file"
            multiple
            className="hidden"
            onChange={(ev) => {
              const files: File[] = Array.from(ev.target.files ?? []);
              (async () => {
                for (const f of files) {
                  try {
                    await api.workspace.rawUpload(tid, f.name, f, root || undefined);
                  } catch (e) {
                    setError(e instanceof Error ? e.message : String(e));
                  }
                }
                load();
              })();
              ev.target.value = "";
            }}
        />
        <Button variant="ghost" size="sm" className="h-7 px-2 text-[11px]" onClick={() => { setCreating(true); setDraftName(""); }}>
          <Plus className="w-3.5 h-3.5" /> 新建
        </Button>
      </div>

      {/* 新建行内输入（文件/文件夹） */}
      {creating && (
        <div className="px-4 py-2 border-b bg-muted/30 flex items-center gap-2 shrink-0">
          <FilePlus2 className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
          <input
            autoFocus
            value={draftName}
            onChange={(e) => setDraftName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") { e.preventDefault(); create("file"); }
              if (e.key === "Escape") { e.preventDefault(); setCreating(false); }
            }}
            placeholder="输入名称（带扩展名，如 报告.docx）…"
            className="flex-1 rounded-md border bg-background px-2 py-1 text-xs outline-none focus:ring-1 focus:ring-ring"
          />
          <Button size="sm" className="h-7 px-2 text-[11px]" onClick={() => create("file")}>文件</Button>
          <Button variant="ghost" size="sm" className="h-7 px-2 text-[11px]" onClick={() => create("dir")}>
            <FolderPlus className="w-3 h-3" /> 文件夹
          </Button>
          <Button variant="ghost" size="sm" className="h-7 px-2 text-[11px]" onClick={() => setCreating(false)}>取消</Button>
        </div>
      )}

      {error && <div className="mx-4 my-1 text-[11px] text-destructive bg-destructive/10 rounded px-2 py-1">{error}</div>}

      {/* 内容区 */}
      <div className="flex-1 min-h-0 overflow-auto p-4">
        {sorted.length === 0 ? (
          <div className="h-full flex flex-col items-center justify-center gap-2 text-muted-foreground">
            <Folder className="w-10 h-10 text-muted-foreground/40" />
            <p className="text-sm">此目录为空</p>
            <p className="text-xs text-muted-foreground/70">点右上角「新建」创建文件，或让 AI 帮你生成</p>
          </div>
        ) : view === "list" ? (
          <table className="w-full text-xs">
            <thead>
              <tr className="text-left text-muted-foreground border-b">
                <th className="py-1.5 px-2 font-normal cursor-pointer select-none" onClick={() => toggleSort("name")}>名称{sortKey === "name" && (sortAsc ? " ↑" : " ↓")}</th>
                <th className="py-1.5 px-2 font-normal cursor-pointer select-none w-44" onClick={() => toggleSort("modified")}>修改时间{sortKey === "modified" && (sortAsc ? " ↑" : " ↓")}</th>
                <th className="py-1.5 px-2 font-normal cursor-pointer select-none w-28" onClick={() => toggleSort("kind")}>类型{sortKey === "kind" && (sortAsc ? " ↑" : " ↓")}</th>
                <th className="py-1.5 px-2 font-normal cursor-pointer select-none w-24 text-right" onClick={() => toggleSort("size")}>大小{sortKey === "size" && (sortAsc ? " ↑" : " ↓")}</th>
              </tr>
            </thead>
            <tbody>
              {sorted.map((e) => {
                const isDir = e.type === "dir";
                const path = e.name; // 首页固定浏览根目录
                const Icon = isDir ? Folder : KIND_ICON[kindOf(e.name)];
                const color = isDir ? "text-sky-500" : KIND_COLOR[kindOf(e.name)];
                return (
                  <tr
                    key={e.name}
                    className="hover:bg-muted/60 cursor-pointer border-b border-border/40"
                    onClick={() => (isDir ? onOpenDir(path) : onOpenFile(path))}
                  >
                    <td className="py-1.5 px-2">
                      <span className="flex items-center gap-2 min-w-0">
                        <Icon className={`w-4 h-4 shrink-0 ${color}`} />
                        <span className="truncate">{e.name}</span>
                      </span>
                    </td>
                    <td className="py-1.5 px-2 text-muted-foreground">{formatTime(e.modified)}</td>
                    <td className="py-1.5 px-2 text-muted-foreground">{isDir ? "文件夹" : KIND_LABEL[kindOf(e.name)]}</td>
                    <td className="py-1.5 px-2 text-right text-muted-foreground">{isDir ? "—" : formatSize(e.size ?? 0)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        ) : (
          <div className="grid grid-cols-[repeat(auto-fill,minmax(120px,1fr))] gap-3">
            {sorted.map((e) => {
              const isDir = e.type === "dir";
              const path = e.name;
              const Icon = isDir ? Folder : KIND_ICON[kindOf(e.name)];
              const color = isDir ? "text-sky-500" : KIND_COLOR[kindOf(e.name)];
              return (
                <button
                  key={e.name}
                  className="rounded-lg border p-3 flex flex-col items-center gap-2 hover:bg-muted transition-colors"
                  title={`${e.name}${isDir ? "" : `（${formatSize(e.size ?? 0)}）`}`}
                  onClick={() => (isDir ? onOpenDir(path) : onOpenFile(path))}
                >
                  <Icon className={`w-9 h-9 ${color}`} />
                  <span className="text-[11px] truncate w-full text-center">{e.name}</span>
                  <span className="text-[10px] text-muted-foreground">{isDir ? "文件夹" : formatSize(e.size ?? 0)}</span>
                </button>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

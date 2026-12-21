// 工作台 Git 管理器——仿 VSCode 源代码管理面板：
//   变更列表分「暂存的更改 / 更改」两组；逐文件 +/− 暂存；
//   提交框（⌘/Ctrl+Enter）；拉取按钮（--ff-only 快进，分叉拒绝）；
//   推送按钮（首次 -u 建立跟踪）；
//   「历史」子页展示提交 log（hash/作者/时间/说明）；
//   非 git 仓库时引导一键初始化；操作输出与错误就地展示。
import { useCallback, useEffect, useState } from "react";
import {
  ChevronDown, ChevronLeft, GitBranch, GitCommitHorizontal, GitCompareArrows, History, Plus, Minus, RefreshCw, Upload, Download, Loader2, Check, File as FileIcon, FileCode2, Trash2, Undo2, FolderOpen,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "../../services/api";
import type { GitCommit, WorkbenchGitStatus } from "../../types";
import type { DiffTarget } from "./DiffView";

const STAGE_DOT: Record<string, string> = {
  staged: "bg-emerald-500",
  modified: "bg-amber-500",
  untracked: "bg-sky-500",
};
const STAGE_LABEL: Record<string, string> = {
  staged: "已暂存",
  modified: "已修改",
  untracked: "未跟踪",
};
// 提交历史里变更文件的状态徽标（A=新增 M=修改 D=删除 R=改名 C=拷贝）。
const FILE_STATUS_STYLE: Record<string, string> = {
  A: "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400",
  M: "bg-amber-500/15 text-amber-600 dark:text-amber-400",
  D: "bg-rose-500/15 text-rose-600 dark:text-rose-400",
  R: "bg-sky-500/15 text-sky-600 dark:text-sky-400",
  C: "bg-violet-500/15 text-violet-600 dark:text-violet-400",
};

export function GitPanel({
  tid,
  root = "",
  refreshKey,
  onOpenFile,
  onShowDiff,
  fileHistoryRequest,
  onFileHistoryConsumed,
  onMutated,
}: {
  tid: string;
  /** 对话工作目录（本机绝对路径）；空 = 沙箱工作区根。 */
  root?: string;
  refreshKey: number;
  onOpenFile?: (path: string) => void;
  /** 点击变更文件/比较提交 → 编辑区只读 diff 视图（由 LocalWorkbench 切页签）。
      变更列表点文件 = 未提交改动 diff（worktree）；历史点文件 = 提交 diff。 */
  onShowDiff?: (target: DiffTarget) => void;
  /** 外部请求打开某文件的提交历史（文件树「历史」按钮）；消费后回调清空。 */
  fileHistoryRequest?: string | null;
  onFileHistoryConsumed?: () => void;
  /** 任何改变工作区/仓库的操作（提交/切换/回退/丢弃/暂存）后回调，
      LocalWorkbench 用它联动刷新文件树。 */
  onMutated?: () => void;
}) {
  const [git, setGit] = useState<WorkbenchGitStatus>({ branch: null, entries: {} });
  const [remote, setRemote] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [output, setOutput] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  // 子视图：changes = 暂存/提交/推送；history = 提交历史。
  const [subView, setSubView] = useState<"changes" | "history">("changes");
  const [commits, setCommits] = useState<GitCommit[]>([]);
  const [loadingLog, setLoadingLog] = useState(false);
  // 展开的提交（hash）→ 变更文件列表；点同一条再点收起。
  const [expandedCommit, setExpandedCommit] = useState<string | null>(null);
  const [commitFiles, setCommitFiles] = useState<{ status: string; path: string; oldPath?: string }[] | null>(null);
  const [loadingFiles, setLoadingFiles] = useState(false);
  // 比较模式：勾选两个提交（a 基准 → b 目标）→ onShowDiff(range)。
  const [compareA, setCompareA] = useState<string | null>(null);
  // 文件历史视图：目标文件 → 该文件的提交列表（--follow，含两两比较）。
  const [fileHistory, setFileHistory] = useState<string | null>(null);
  const [fileCommits, setFileCommits] = useState<GitCommit[]>([]);
  const [loadingFileLog, setLoadingFileLog] = useState(false);
  // 分支选择器：当前分支可点 → 弹层（列表 + 新建）。
  const [branchMenu, setBranchMenu] = useState(false);
  const [branchList, setBranchList] = useState<string[]>([]);
  const [newBranch, setNewBranch] = useState("");
  const [creatingBranch, setCreatingBranch] = useState(false);

  const loadBranches = () => {
    api.workspace.gitBranches(tid, root || undefined)
      .then((r) => setBranchList(r.branches || []))
      .catch(() => {});
  };

  const checkout = (name: string) => {
    if (name === git.branch) { setBranchMenu(false); return; }
    void guard("checkout", async () => {
      const r = await api.workspace.gitBranchCheckout(tid, name, root || undefined);
      setGit({ branch: r.current, entries: r.entries || {}, letters: r.letters });
      setOutput(`已切换到分支 ${name}`);
      setBranchMenu(false);
      onMutated?.();
      refresh();
    });
  };

  const deleteBranch = (name: string, force = false) => {
    if (!tid) return;
    void guard("branch-del", async () => {
      await api.workspace.gitBranchDelete(tid, name, root || undefined, force);
      setOutput(`已删除分支 ${name}`);
      loadBranches();
    });
  };

  // 回退弹窗（Electron 不支持 window.prompt，必须自绘）：
  // {sha, subject} + 模式选择；hard 需额外确认。
  const [resetDialog, setResetDialog] = useState<{ sha: string; subject: string; mode: "soft" | "mixed" | "hard" } | null>(null);

  const doReset = () => {
    if (!tid || !resetDialog) return;
    const { sha, mode } = resetDialog;
    if (mode === "hard" && !window.confirm("hard 模式会丢弃该提交之后的全部变更，且不可恢复。确定继续？")) return;
    setResetDialog(null);
    void guard("reset", async () => {
      await api.workspace.gitReset(tid, sha, mode, root || undefined);
      setOutput(`已回退（${mode}）到 ${sha.slice(0, 8)}`);
      setFileHistory(null);
      setExpandedCommit(null);
      onMutated?.();
      refresh();
    });
  };

  const discardPaths = (paths: string[]) => {
    if (!tid || !paths.length) return;
    const label = paths.length === 1 ? paths[0] : `${paths.length} 个变更`;
    if (!window.confirm(`丢弃「${label}」的工作区修改？\n· 未暂存的修改将被还原\n· 未跟踪文件将被删除\n· 已暂存内容不受影响\n此操作不可撤销。`)) return;
    void guard("discard", async () => {
      // 后端返回最新 git 状态——写回让变更列表即时清掉已丢弃项。
      const r = await api.workspace.gitDiscard(tid, paths, root || undefined);
      setGit({ branch: r.branch, entries: r.entries, letters: r.letters });
      setOutput(`已丢弃 ${label}`);
      onMutated?.();
    });
  };

  const createBranch = async () => {
    const name = newBranch.trim();
    if (!tid || !name || creatingBranch) return;
    setCreatingBranch(true);
    setError(null);
    try {
      await api.workspace.gitBranchCreate(tid, name, root || undefined);
      setNewBranch("");
      setBranchList(await api.workspace.gitBranches(tid, root || undefined).then((r) => r.branches || []));
      setOutput(`已创建分支 ${name}（未切换）`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setCreatingBranch(false);
    }
  };

  const openFileHistory = (path: string) => {
    setFileHistory(path);
    setFileCommits([]);
    setLoadingFileLog(true);
    setCompareA(null);
    api.workspace.gitFileLog(tid, path, root || undefined)
      .then(setFileCommits)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoadingFileLog(false));
  };

  // 外部请求（文件树「历史」按钮）：打开指定文件的提交历史并切到该视图。
  useEffect(() => {
    if (fileHistoryRequest) {
      openFileHistory(fileHistoryRequest);
      onFileHistoryConsumed?.();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fileHistoryRequest, tid, root]);

  const toggleCompare = (hash: string) => {
    if (compareA === hash) {
      setCompareA(null);
      return;
    }
    setCompareA(hash);
  };

  const compareWith = (hash: string, list: GitCommit[], path?: string) => {
    if (!compareA || compareA === hash) return;
    // 按时间顺序定向：a=旧（基准），b=新（目标），diff 语义 = a → b 改了什么。
    const a = list.find((c) => c.hash === compareA);
    const b = list.find((c) => c.hash === hash);
    if (!a || !b) return;
    const [oldSha, newSha] = a.timestamp <= b.timestamp ? [a.hash, b.hash] : [b.hash, a.hash];
    if (onShowDiff) onShowDiff({ kind: "range", shaA: oldSha, shaB: newSha, path });
    setCompareA(null);
  };

  const openDiff = (sha: string, path: string) => {
    // 交给父级（LocalWorkbench）在编辑区渲染只读 diff 页签。
    if (onShowDiff) onShowDiff({ kind: "commit", sha, path });
  };

  const toggleCommit = (hash: string) => {
    if (expandedCommit === hash) {
      setExpandedCommit(null);
      setCommitFiles(null);
      return;
    }
    setExpandedCommit(hash);
    setCommitFiles(null);
    setLoadingFiles(true);
    api.workspace.gitCommitDetail(tid, hash, root || undefined)
      .then((r) => setCommitFiles(r.files))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoadingFiles(false));
  };

  const refresh = useCallback(() => {
    api.workspace.gitStatus(tid, root || undefined).then((s) => {
      setGit(s);
    }).catch(() => {});
    // 历史与状态一起刷新（提交/推送后 entries 与 log 都会变）。
    setLoadingLog(true);
    api.workspace.gitLog(tid, root || undefined).then(setCommits).catch(() => {}).finally(() => setLoadingLog(false));
  }, [tid, root]);

  useEffect(() => {
    refresh();
    // 远端地址只读一次（决定推送按钮可用性与提示文案）。
    // gitStatus 不回 remote——用 remote_url 走独立探测：此处复用 push 的
    // 预检即可；为省一个接口，非仓库时 push 会给明确文案。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tid, root, refreshKey]);

  const guard = async (tag: string, fn: () => Promise<void>) => {
    if (busy) return;
    setBusy(tag);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const stagePaths = (paths: string[]) =>
    guard("stage", async () => {
      const r = await api.workspace.gitStage(tid, paths, root || undefined);
      setGit({ branch: r.branch, entries: r.entries, letters: r.letters });
      setOutput(`已暂存 ${paths.length || "全部"} 个变更`);
    });

  const unstagePaths = (paths: string[]) =>
    guard("unstage", async () => {
      const r = await api.workspace.gitUnstage(tid, paths, root || undefined);
      setGit({ branch: r.branch, entries: r.entries, letters: r.letters });
      setOutput("已取消暂存");
    });

  const doCommit = () =>
    guard("commit", async () => {
      const r = await api.workspace.gitCommit(tid, message, root || undefined);
      setGit({ branch: r.branch, entries: r.entries, letters: r.letters });
      setMessage("");
      setOutput(`提交完成：${r.summary}`);
      onMutated?.();
    });

  const doPush = () =>
    guard("push", async () => {
      const r = await api.workspace.gitPush(tid, root || undefined);
      setGit({ branch: r.branch, entries: r.entries, letters: r.letters });
      setOutput(r.output || "已推送");
    });

  const doPull = () =>
    guard("pull", async () => {
      const r = await api.workspace.gitPull(tid, root || undefined);
      setGit({ branch: r.branch, entries: r.entries, letters: r.letters });
      // 快进时把「更新了什么」带进成功消息，让用户知道拉下来了什么。
      const what = r.fastForward
        ? `快进 ${r.changed.length} 个文件${r.changed.length ? `：\n${r.changed.slice(0, 10).join("、")}${r.changed.length > 10 ? " 等" : ""}` : ""}`
        : "已是最新";
      setOutput(`${r.output || "已拉取"}\n${what}`);
      onMutated?.(); // 快进会改工作区文件——通知文件树刷新。
    });

  const initRepo = () =>
    guard("init", async () => {
      const r = await api.workspace.gitInit(tid, root || undefined);
      setOutput(r.initialized ? `已初始化 git 仓库（分支 ${r.branch}）` : "该目录已是 git 仓库");
      refresh();
    });

  // 变更分组：staged 一组；modified/untracked 一组。
  const entries = Object.entries(git.entries || {}) as [string, string][];
  const staged = entries.filter(([, s]) => s === "staged");
  const changes = entries.filter(([, s]) => s !== "staged");
  const isRepo = git.branch != null;
  // VSCode 源代码管理风格：文件名为主体，所在目录以淡色尾随显示。
  const fileName = (path: string) => path.split("/").pop() || path;
  const fileDir = (path: string) => {
    const idx = path.lastIndexOf("/");
    return idx < 0 ? "" : path.slice(0, idx + 1);
  };
  // 字母徽标配色（A=新增绿 M=修改黄 D=删除红 R=改名蓝 U=未跟踪天蓝），
  // 与历史区 FILE_STATUS_STYLE 同一视觉体系。
  const LETTER_STYLE: Record<string, string> = {
    A: "text-emerald-600 dark:text-emerald-400",
    M: "text-amber-600 dark:text-amber-400",
    D: "text-rose-600 dark:text-rose-400",
    R: "text-sky-600 dark:text-sky-400",
    U: "text-sky-500 dark:text-sky-400",
  };

  const renderFile = (path: string, status: string, stagedGroup: boolean) => {
    const letter = git.letters?.[path] ?? (status === "untracked" ? "U" : status === "staged" ? "A" : "M");
    return (
    <div
      key={`${stagedGroup}-${path}`}
      className="group flex items-center gap-1.5 px-2 py-1 text-xs hover:bg-muted transition-colors cursor-pointer"
      onClick={() => {
        // 点击变更文件 = 查看未提交改动 diff（工作区 vs 暂存区 / 暂存区 vs HEAD）。
        if (onShowDiff) onShowDiff({ kind: "worktree", path, staged: status === "staged" });
        else onOpenFile?.(path);
      }}
      title={`${path}\n${letter}（${STAGE_LABEL[status]}）\n点击查看改动（未提交 diff）`}
    >
      {stagedGroup ? (
        <Minus className="w-3 h-3 text-muted-foreground shrink-0" />
      ) : (
        <Plus className="w-3 h-3 text-muted-foreground shrink-0" />
      )}
      <span
        className={`w-3.5 shrink-0 text-center font-bold text-[10px] font-mono select-none ${LETTER_STYLE[letter] ?? "text-muted-foreground"}`}
        title={`${letter} = ${letter === "U" ? "未跟踪" : letter === "A" ? "新增" : letter === "M" ? "修改" : letter === "D" ? "删除" : letter === "R" ? "改名" : letter}`}
      >
        {letter}
      </span>
      {/* 删除态：文件名加删除线（VSCode 风格），颜色随之减淡。 */}
      <span className={`truncate font-medium ${letter === "D" ? "line-through text-muted-foreground/70" : ""}`}>{fileName(path)}</span>
      {fileDir(path) && (
        <span className="text-[10px] text-muted-foreground/70 truncate shrink-0">{fileDir(path)}</span>
      )}
      <span className="text-[10px] text-muted-foreground/70 shrink-0 hidden group-hover:inline">
        {STAGE_LABEL[status]}
      </span>
      <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${STAGE_DOT[status]}`} />
      <Button
        variant="ghost" size="icon" className="h-5 w-5 shrink-0 text-muted-foreground/60 hover:text-foreground"
        title="在编辑器中打开当前内容"
        disabled={!!busy}
        onClick={(ev) => { ev.stopPropagation(); onOpenFile?.(path); }}
      >
        <FileCode2 className="w-3 h-3" />
      </Button>
      {!stagedGroup && (
        <Button
          variant="ghost" size="icon" className="h-5 w-5 shrink-0 text-muted-foreground/60 hover:text-rose-500"
          title="丢弃此文件的工作区修改（未暂存的还原 / 未跟踪的删除）"
          disabled={!!busy}
          onClick={(ev) => { ev.stopPropagation(); discardPaths([path]); }}
        >
          <Undo2 className="w-3 h-3" />
        </Button>
      )}
      <Button
        variant="ghost" size="icon" className="h-5 w-5 shrink-0"
        title="查看此文件的提交历史（含两版本比较）"
        disabled={!!busy}
        onClick={(ev) => { ev.stopPropagation(); openFileHistory(path); }}
      >
        <History className="w-3 h-3" />
      </Button>
      <Button
        variant="ghost" size="icon" className="h-5 w-5 shrink-0"
        title={stagedGroup ? "取消暂存" : "暂存"}
        disabled={!!busy}
        onClick={(ev) => { ev.stopPropagation(); (stagedGroup ? unstagePaths([path]) : stagePaths([path])); }}
      >
        {stagedGroup ? <Minus className="w-3 h-3" /> : <Plus className="w-3 h-3" />}
      </Button>
    </div>
    );
  };

  return (
    <div className="h-full flex flex-col bg-card">
      {/* 标题栏 */}
      <div className="px-3 py-2 border-b flex items-center gap-1.5 shrink-0">
        <GitBranch className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
        {isRepo ? (
          <div className="relative min-w-0 flex-1">
            <button
              className="flex items-center gap-1 text-[11px] font-medium truncate max-w-full hover:text-primary transition-colors"
              title="切换分支"
              onClick={() => {
                setBranchMenu((v) => !v);
                loadBranches();
              }}
            >
              <span className="truncate">{git.branch}</span>
              <ChevronDown className="w-3 h-3 shrink-0 text-muted-foreground" />
            </button>
            {branchMenu && (
              <div className="absolute left-0 top-7 z-20 w-full min-w-[180px] rounded-lg border bg-popover shadow-lg p-1">
                <div className="max-h-[200px] overflow-auto">
                  {branchList.map((b) => (
                    <div
                      key={b}
                      className={`group flex items-center gap-1.5 rounded-md px-2 py-1.5 text-xs transition-colors ${b === git.branch ? "bg-primary/10 text-foreground font-medium" : "hover:bg-muted text-muted-foreground"}`}
                    >
                      <button
                        className="flex items-center gap-1.5 min-w-0 flex-1 text-left"
                        title={b === git.branch ? "当前分支" : `切换到 ${b}`}
                        onClick={() => checkout(b)}
                      >
                        <GitBranch className="w-3 h-3 shrink-0" />
                        <span className="truncate flex-1">{b}</span>
                        {b === git.branch && <span className="text-[10px] text-muted-foreground shrink-0">当前</span>}
                      </button>
                      {b !== git.branch && (
                        <button
                          className="w-5 h-5 rounded flex items-center justify-center text-muted-foreground/50 hover:text-rose-500 shrink-0 opacity-0 group-hover:opacity-100 transition-opacity"
                          title="删除分支（未合并时提示强删）"
                          onClick={() => {
                            if (!window.confirm(`删除分支「${b}」？`)) return;
                            void guard("branch-del", async () => {
                              try {
                                await api.workspace.gitBranchDelete(tid, b, root || undefined, false);
                                setOutput(`已删除分支 ${b}`);
                                loadBranches();
                              } catch (e) {
                                const msg = e instanceof Error ? e.message : String(e);
                                if (window.confirm(`${msg}\n\n要用 -D 强制删除吗？（未合并的提交将丢失）`)) {
                                  void guard("branch-del-force", async () => {
                                    await api.workspace.gitBranchDelete(tid, b, root || undefined, true);
                                    setOutput(`已强删分支 ${b}`);
                                    loadBranches();
                                  });
                                }
                              }
                            });
                          }}
                        >
                          <Trash2 className="w-3 h-3" />
                        </button>
                      )}
                    </div>
                  ))}
                  {!branchList.length && <p className="px-2 py-1.5 text-[10px] text-muted-foreground">（无分支）</p>}
                </div>
                <div className="flex items-center gap-1 border-t mt-1 pt-1">
                  <input
                    value={newBranch}
                    onChange={(e) => setNewBranch(e.target.value)}
                    onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); void createBranch(); } }}
                    placeholder="新分支名…"
                    className="flex-1 min-w-0 rounded-md border bg-background px-2 py-1 text-[11px] outline-none focus:ring-1 focus:ring-ring"
                  />
                  <Button variant="ghost" size="icon" className="h-6 w-6" title="新建分支（不切换）" disabled={!newBranch.trim() || creatingBranch} onClick={() => void createBranch()}>
                    {creatingBranch ? <Loader2 className="w-3 h-3 animate-spin" /> : <Plus className="w-3 h-3" />}
                  </Button>
                </div>
              </div>
            )}
          </div>
        ) : (
          <button
            className="text-[11px] text-muted-foreground hover:text-foreground underline decoration-dotted underline-offset-2"
            title="在此目录初始化 git 仓库"
            onClick={() => void initRepo()}
          >
            非 git 仓库 · 点击初始化
          </button>
        )}
        <div className="flex-1" />
        <Button variant="ghost" size="icon" className="h-6 w-6" title="刷新状态" onClick={refresh}>
          <RefreshCw className="w-3.5 h-3.5" />
        </Button>
      </div>

      {root && (
        <div className="px-3 py-1.5 border-b bg-muted/30 flex items-center gap-1.5 shrink-0" title={`工作目录：${root}`}>
          <FolderOpen className="w-3 h-3 text-sky-500 shrink-0" />
          <span className="text-[10px] text-muted-foreground truncate">{root}/</span>
        </div>
      )}

      {error && <div className="mx-2 my-1 text-[10px] text-destructive bg-destructive/10 rounded px-2 py-1 whitespace-pre-wrap">{error}</div>}
      {output && !error && (
        <div className="mx-2 my-1 text-[10px] text-emerald-600 dark:text-emerald-400 bg-emerald-500/10 rounded px-2 py-1 flex items-start gap-1">
          <Check className="w-3 h-3 shrink-0 mt-0.5" />
          <span className="whitespace-pre-wrap break-all flex-1">{output}</span>
          <button className="shrink-0 text-muted-foreground hover:text-foreground" onClick={() => setOutput(null)}>✕</button>
        </div>
      )}

      {/* === 文件历史视图（最高优先级）：目标文件的提交列表 + 两两比较 === */}
      {fileHistory && (
        <div className="flex-1 min-h-0 flex flex-col">
          <div className="px-3 py-2 border-b flex items-center gap-1.5 shrink-0">
            <button
              className="flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground transition-colors"
              title="返回 Git 面板"
              onClick={() => { setFileHistory(null); setCompareA(null); }}
            >
              <ChevronLeft className="w-3.5 h-3.5" /> 返回
            </button>
            <FileIcon className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
            <p className="text-[11px] font-medium truncate flex-1" title={fileHistory}>{fileHistory.split("/").pop()}</p>
          </div>
          <div className="flex-1 overflow-auto px-2 py-2 space-y-1">
            {loadingFileLog && <p className="text-center text-[11px] text-muted-foreground py-4">加载文件历史…</p>}
            {!loadingFileLog && !fileCommits.length && (
              <p className="text-center text-[11px] text-muted-foreground/70 py-4">该文件没有提交记录</p>
            )}
            {compareA && (
              <div className="mx-1 mb-1 px-2 py-1.5 rounded-md bg-primary/10 text-[10px] text-foreground flex items-center gap-1.5">
                <GitCompareArrows className="w-3 h-3 shrink-0" />
                <span className="flex-1 truncate">已选基准 {compareA.slice(0, 8)}——点另一条的「比较」</span>
                <button className="text-muted-foreground hover:text-foreground shrink-0" title="取消" onClick={() => setCompareA(null)}>✕</button>
              </div>
            )}
            {fileCommits.map((c) => (
              <div
                key={`fh-${c.hash}`}
                className={`flex items-start gap-2 px-2 py-1.5 rounded-md transition-colors cursor-pointer hover:bg-muted ${compareA === c.hash ? "bg-primary/10" : ""}`}
                title={`${c.hash}\n${c.author}\n点击查看此版本该文件的差异`}
                onClick={() => openDiff(c.hash, fileHistory)}
              >
                <GitCommitHorizontal className="w-3.5 h-3.5 text-muted-foreground shrink-0 mt-0.5" />
                <div className="min-w-0 flex-1">
                  <p className="text-xs truncate">{c.subject}</p>
                  <p className="text-[10px] text-muted-foreground/70 truncate">
                    <span className="font-mono">{c.short}</span> · {c.author} ·{" "}
                    {new Date(c.timestamp * 1000).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })}
                  </p>
                </div>
                {fileCommits.length > 1 && (
                  <button
                    className={`shrink-0 text-[10px] px-1.5 py-0.5 rounded transition-colors ${compareA === c.hash ? "bg-primary text-primary-foreground" : "text-muted-foreground/70 hover:text-foreground hover:bg-muted"}`}
                    title={compareA === c.hash ? "取消基准" : compareA ? `与 ${compareA.slice(0, 8)} 比较此文件` : "设为比较基准"}
                    onClick={(ev) => {
                      ev.stopPropagation();
                      if (compareA && compareA !== c.hash) compareWith(c.hash, fileCommits, fileHistory ?? undefined);
                      else toggleCompare(c.hash);
                    }}
                  >
                    <GitCompareArrows className="w-3 h-3 inline" />
                    {compareA === c.hash ? "基准" : "比较"}
                  </button>
                )}
                <button
                  className="shrink-0 text-[10px] px-1.5 py-0.5 rounded text-muted-foreground/70 hover:text-amber-600 hover:bg-muted transition-colors"
                  title={`回退到此处（${c.short}）——soft 保留变更为暂存`}
                  onClick={(ev) => { ev.stopPropagation(); setResetDialog({ sha: c.hash, subject: c.subject, mode: "soft" }); }}
                >
                  <Undo2 className="w-3 h-3 inline" />
                  回退
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* 子视图切换：变更（暂存/提交/推送）/ 历史（提交 log）——文件历史视图激活时隐藏 */}
      {!fileHistory && (
      <div className="flex border-b shrink-0">
        <button
          onClick={() => setSubView("changes")}
          className={`flex-1 flex items-center justify-center gap-1 py-1.5 text-[11px] transition-colors ${subView === "changes" ? "text-foreground border-b-2 border-primary font-medium" : "text-muted-foreground hover:text-foreground"}`}
        >
          <GitBranch className="w-3.5 h-3.5" /> 变更
        </button>
        <button
          onClick={() => setSubView("history")}
          className={`flex-1 flex items-center justify-center gap-1 py-1.5 text-[11px] transition-colors ${subView === "history" ? "text-foreground border-b-2 border-primary font-medium" : "text-muted-foreground hover:text-foreground"}`}
        >
          <GitCommitHorizontal className="w-3.5 h-3.5" /> 历史
          {!!commits.length && <span className="text-[10px] text-muted-foreground/70">{commits.length}</span>}
        </button>
      </div>
      )}

      {/* === 历史子页 === */}
      {subView === "history" && !fileHistory && (
        <div className="flex-1 overflow-auto px-2 py-2 space-y-1">
          {loadingLog && <p className="text-center text-[11px] text-muted-foreground py-4">加载历史…</p>}
          {!loadingLog && isRepo && !commits.length && (
            <p className="text-center text-[11px] text-muted-foreground/70 py-4">还没有提交</p>
          )}
          {!isRepo && (
            <p className="text-center text-[11px] text-muted-foreground/70 py-4">初始化仓库后可查看历史</p>
          )}
          {compareA && (
            <div className="mx-1 mb-1 px-2 py-1.5 rounded-md bg-primary/10 text-[10px] text-foreground flex items-center gap-1.5">
              <GitCompareArrows className="w-3 h-3 shrink-0" />
              <span className="flex-1 truncate">已选基准 {compareA.slice(0, 8)}——点击另一条提交的「比较」</span>
              <button className="text-muted-foreground hover:text-foreground shrink-0" title="取消比较" onClick={() => setCompareA(null)}>✕</button>
            </div>
          )}
          {commits.map((c) => {
            const isExpanded = expandedCommit === c.hash;
            return (
              <div key={c.hash}>
                <div
                  onClick={() => toggleCommit(c.hash)}
                  className={`flex items-start gap-2 px-2 py-1.5 rounded-md transition-colors cursor-pointer ${isExpanded ? "bg-muted" : "hover:bg-muted"}`}
                  title={`${c.hash}\n${c.author}\n点击查看变更文件`}
                >
                  <GitCommitHorizontal className="w-3.5 h-3.5 text-muted-foreground shrink-0 mt-0.5" />
                  <div className="min-w-0 flex-1">
                    <p className="text-xs truncate">{c.subject}</p>
                    <p className="text-[10px] text-muted-foreground/70 truncate">
                      <span className="font-mono">{c.short}</span> · {c.author} ·{" "}
                      {new Date(c.timestamp * 1000).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })}
                    </p>
                  </div>
                  {/* 比较勾选：未选时「比较」标记基准；已选基准时点其他条目「比较」生成 diff */}
                  {commits.length > 1 && (
                    <button
                      className={`shrink-0 text-[10px] px-1.5 py-0.5 rounded transition-colors ${compareA === c.hash ? "bg-primary text-primary-foreground" : "text-muted-foreground/70 hover:text-foreground hover:bg-muted"}`}
                      title={compareA === c.hash ? "取消基准" : compareA ? `与 ${compareA.slice(0, 8)} 比较` : "设为比较基准"}
                      onClick={(ev) => {
                        ev.stopPropagation();
                        if (compareA && compareA !== c.hash) compareWith(c.hash, commits);
                        else toggleCompare(c.hash);
                      }}
                    >
                      <GitCompareArrows className="w-3 h-3 inline" />
                      {compareA === c.hash ? "基准" : "比较"}
                    </button>
                  )}
                  <button
                    className="shrink-0 text-[10px] px-1.5 py-0.5 rounded text-muted-foreground/70 hover:text-amber-600 hover:bg-muted transition-colors"
                    title={`回退到此处（${c.short}）——soft 保留变更为暂存`}
                    onClick={(ev) => { ev.stopPropagation(); setResetDialog({ sha: c.hash, subject: c.subject, mode: "soft" }); }}
                  >
                    <Undo2 className="w-3 h-3 inline" />
                    回退
                  </button>
                </div>
                {isExpanded && (
                  <div className="ml-6 mt-0.5 mb-1 space-y-0.5">
                    {loadingFiles && <p className="px-2 py-1 text-[10px] text-muted-foreground">加载变更文件…</p>}
                    {commitFiles?.map((f) => (
                      <button
                        key={`${f.status}-${f.path}`}
                        className="w-full flex items-center gap-1.5 px-2 py-0.5 text-[10px] text-muted-foreground hover:bg-muted rounded transition-colors text-left"
                        title={`${f.status} ${f.oldPath ? `${f.oldPath} → ` : ""}${f.path}\n点击查看差异`}
                        onClick={() => openDiff(c.hash, f.path)}
                      >
                        <span className={`w-3.5 h-3.5 rounded flex items-center justify-center shrink-0 font-bold text-[9px] ${FILE_STATUS_STYLE[f.status] ?? "bg-muted text-muted-foreground"}`}>{f.status}</span>
                        <span className="truncate flex-1">{f.oldPath ? `${f.oldPath.split("/").pop()} → ${f.path.split("/").pop()}` : f.path.split("/").pop()}</span>
                      </button>
                    ))}
                    {commitFiles && !commitFiles.length && !loadingFiles && (
                      <p className="px-2 py-1 text-[10px] text-muted-foreground/60">（无文件变更信息）</p>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* === 变更子页 === */}
      {subView === "changes" && !fileHistory && (
      <>
      {/* 提交框（VSCode 源代码管理核心交互） */}
      <div className="px-2 pt-2 shrink-0">
        <textarea
          value={message}
          onChange={(e) => setMessage(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); void doCommit(); }
          }}
          placeholder={isRepo ? "提交说明（⌘/Ctrl+Enter 提交）" : "初始化 git 仓库后可提交"}
          disabled={!isRepo || busy === "commit"}
          rows={2}
          className="w-full rounded-md border bg-background px-2.5 py-2 text-xs outline-none focus:ring-1 focus:ring-ring resize-y disabled:opacity-50"
        />
        <div className="flex gap-1.5 mt-1.5">
          <Button
            variant="outline" size="sm" className="flex-1 h-7 text-[11px]"
            disabled={!isRepo || !staged.length || !message.trim() || !!busy}
            title={staged.length ? `提交 ${staged.length} 个暂存变更` : "暂存区为空：先在下方列表点 + 暂存"}
            onClick={() => void doCommit()}
          >
            {busy === "commit" ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Check className="w-3.5 h-3.5" />}
            提交{staged.length ? ` (${staged.length})` : ""}
          </Button>
          <Button
            variant="outline" size="sm" className="h-7 text-[11px]"
            disabled={!isRepo || !!busy}
            title="拉取远端并快进合并（分叉或冲突时拒绝并提示处理）"
            onClick={() => void doPull()}
          >
            {busy === "pull" ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Download className="w-3.5 h-3.5" />}
            拉取
          </Button>
          <Button
            variant="outline" size="sm" className="h-7 text-[11px]"
            disabled={!isRepo || !!busy}
            title="推送当前分支到 origin（未配置远端时会给出指引）"
            onClick={() => void doPush()}
          >
            {busy === "push" ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Upload className="w-3.5 h-3.5" />}
            推送
          </Button>
        </div>
      </div>

      {/* 变更列表 */}
      <div className="flex-1 overflow-auto px-2 py-2 space-y-2">
        {isRepo && (
          <>
            <div>
              <div className="flex items-center gap-1 px-2 py-1">
                <ChevronDown className="w-3 h-3 text-muted-foreground" />
                <span className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/70">暂存的更改</span>
                <span className="text-[10px] text-muted-foreground/70">{staged.length}</span>
                <div className="flex-1" />
                {changes.length > 0 && (
                  <button
                    className="text-[10px] text-muted-foreground hover:text-foreground"
                    title="暂存全部变更"
                    disabled={!!busy}
                    onClick={() => void stagePaths([])}
                  >全部暂存</button>
                )}
              </div>
              {staged.map(([p, s]) => renderFile(p, s, true))}
              {!staged.length && <p className="px-4 py-1 text-[10px] text-muted-foreground/60">（空）</p>}
            </div>
            <div>
              <div className="flex items-center gap-1 px-2 py-1">
                <ChevronDown className="w-3 h-3 text-muted-foreground" />
                <span className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/70">更改</span>
                <span className="text-[10px] text-muted-foreground/70">{changes.length}</span>
                <div className="flex-1" />
                {staged.length > 0 && (
                  <button
                    className="text-[10px] text-muted-foreground hover:text-foreground"
                    title="取消全部暂存"
                    disabled={!!busy}
                    onClick={() => void unstagePaths([])}
                  >全部取消</button>
                )}
                {changes.length > 0 && (
                  <button
                    className="text-[10px] text-muted-foreground/70 hover:text-rose-600"
                    title="丢弃全部未暂存变更（已暂存不动）"
                    disabled={!!busy}
                    onClick={() => discardPaths(changes.map(([p]) => p))}
                  >全部丢弃</button>
                )}
              </div>
              {changes.map(([p, s]) => renderFile(p, s, false))}
              {!changes.length && <p className="px-4 py-1 text-[10px] text-muted-foreground/60">（无未暂存变更）</p>}
            </div>
            {!entries.length && (
              <p className="text-center text-[11px] text-muted-foreground/70 py-4">工作区干净，没有变更</p>
            )}
          </>
        )}
        {!isRepo && (
          <p className="text-center text-[11px] text-muted-foreground/70 py-4">
            当前目录还不是 git 仓库<br />点上方链接初始化后即可暂存 / 提交 / 推送
          </p>
        )}
      </div>
      </>
      )}

      {/* 回退确认弹窗（Electron 无 window.prompt，自绘） */}
      {resetDialog && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-6" onClick={() => setResetDialog(null)}>
          <div className="bg-card border rounded-xl shadow-2xl max-w-sm w-full p-4 space-y-3" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center gap-2">
              <Undo2 className="w-4 h-4 text-amber-600 shrink-0" />
              <p className="text-sm font-medium flex-1">回退提交记录</p>
              <button className="text-muted-foreground hover:text-foreground" onClick={() => setResetDialog(null)}>✕</button>
            </div>
            <p className="text-xs text-muted-foreground">
              回退到 <span className="font-mono text-foreground">{resetDialog.sha.slice(0, 8)}</span>「{resetDialog.subject}」，该提交之后的记录将被撤销。
            </p>
            <div className="space-y-1.5">
              {([
                { value: "soft", label: "soft — 变更保留在暂存区（推荐，不丢内容）" },
                { value: "mixed", label: "mixed — 变更退回工作区（未暂存）" },
                { value: "hard", label: "hard — 变更全部丢弃（危险！）" },
              ] as const).map((opt) => (
                <label key={opt.value} className={`flex items-center gap-2 rounded-md border px-2.5 py-2 text-xs cursor-pointer transition-colors ${resetDialog.mode === opt.value ? "border-primary bg-primary/5" : "hover:bg-muted"}`}>
                  <input
                    type="radio"
                    checked={resetDialog.mode === opt.value}
                    onChange={() => setResetDialog({ ...resetDialog, mode: opt.value })}
                  />
                  <span className={opt.value === "hard" ? "text-rose-600 dark:text-rose-400" : ""}>{opt.label}</span>
                </label>
              ))}
            </div>
            <div className="flex justify-end gap-2 pt-1">
              <Button variant="outline" size="sm" onClick={() => setResetDialog(null)}>取消</Button>
              <Button size="sm" variant={resetDialog.mode === "hard" ? "destructive" : "default"} onClick={doReset}>
                <Undo2 className="w-3.5 h-3.5 mr-1" />
                确认回退（{resetDialog.mode}）
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

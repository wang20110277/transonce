// 工作台差异视图——在编辑区以只读模式渲染 unified diff（GitHub 式着色）：
//   + 行绿底 / − 行红底 / @@ hunk 头灰底 / 元信息行弱化。
// 三种目标形态：
//   {sha, path}：单个提交中某文件的变更（历史 → 文件点击）；
//   {shaA, shaB}：任意两个提交之间的全部差异（历史勾选 A/B 比较）；
//   {path, staged}：工作区未提交改动（Git 面板变更列表点击文件）。
// 来源：Git 面板历史 / 变更列表；ESC 或按钮返回编辑。
import { useEffect, useState } from "react";
import { FileCode2, X, Loader2, ArrowLeft, GitCompareArrows } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "../../services/api";

export type DiffTarget =
  | { kind: "commit"; sha: string; path: string }
  | { kind: "range"; shaA: string; shaB: string; path?: string }
  | { kind: "worktree"; path: string; staged: boolean };

export function DiffView({
  tid,
  target,
  root,
  onBack,
  hidden = false,
}: {
  tid: string;
  target: DiffTarget | null;
  root?: string;
  /** 返回编辑页签（或关闭）。 */
  onBack: () => void;
  /** keep-alive 隐藏（tab 切走）：DOM 保留不卸载。 */
  hidden?: boolean;
}) {
  const [diff, setDiff] = useState<string>("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!target || !tid) return;
    setLoading(true);
    setError(null);
    setDiff("");
    const req = target.kind === "commit"
      ? api.workspace.gitDiff(tid, target.sha, target.path, root)
      : target.kind === "worktree"
        ? api.workspace.gitWorktreeDiff(tid, target.path, target.staged, root)
        : api.workspace.gitRangeDiff(tid, target.shaA, target.shaB, root, target.path);
    req.then((r) => setDiff(r.diff))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
  }, [tid, target, root]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // ESC 只在差异页可见时生效（keep-alive 隐藏时不能全局抢键）。
      if (e.key === "Escape" && !hidden) onBack();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onBack, hidden]);

  if (!target) return null;

  const plus = diff.split("\n").filter((l) => l.startsWith("+") && !l.startsWith("+++")).length;
  const minus = diff.split("\n").filter((l) => l.startsWith("-") && !l.startsWith("---")).length;
  const title = target.kind === "range" && !target.path ? "两个提交比较" : (target.path ?? "").split("/").pop() || "差异";
  const subtitle = target.kind === "commit"
    ? target.path
    : target.kind === "worktree"
      ? `${target.staged ? "暂存区 vs HEAD" : "工作区 vs 暂存区"}`
      : `${target.shaA.slice(0, 8)} ↔ ${target.shaB.slice(0, 8)}`;

  return (
    <div hidden={hidden} className="flex-1 min-w-0 flex flex-col bg-card">
      {/* 头部：标题 + 提交 + 增删统计 + 返回 */}
      <div className="h-12 px-4 flex items-center gap-2.5 border-b shrink-0">
        <Button variant="ghost" size="icon" className="h-7 w-7" title="返回编辑（ESC）" onClick={onBack}>
          <ArrowLeft className="w-3.5 h-3.5" />
        </Button>
        {target.kind === "commit" ? (
          <FileCode2 className="w-4 h-4 text-muted-foreground shrink-0" />
        ) : (
          <GitCompareArrows className="w-4 h-4 text-muted-foreground shrink-0" />
        )}
        <p className="text-sm font-medium truncate flex-1" title={subtitle}>
          {title}
          <span className="text-muted-foreground font-normal text-[11px] ml-2">{subtitle}</span>
        </p>
        {!!diff && (
          <span className="text-[10px] shrink-0 flex items-center gap-1 font-mono">
            <span className="text-emerald-600 dark:text-emerald-400">+{plus}</span>
            <span className="text-rose-600 dark:text-rose-400">−{minus}</span>
          </span>
        )}
      </div>

      {/* 只读 diff 主体 */}
      <div className="flex-1 overflow-auto py-2 font-mono text-[11px] leading-5">
        {loading && (
          <div className="flex items-center justify-center gap-2 py-10 text-muted-foreground text-xs">
            <Loader2 className="w-4 h-4 animate-spin" /> 加载差异…
          </div>
        )}
        {error && <div className="mx-3 my-1 text-[11px] text-destructive bg-destructive/10 rounded px-2 py-1.5 whitespace-pre-wrap">{error}</div>}
        {!loading && !error && !diff && (
          <div className="flex flex-col items-center justify-center gap-2 py-10 text-muted-foreground">
            <X className="w-8 h-8 opacity-30" />
            <p className="text-xs">无差异内容（两个提交相同或未变更）</p>
          </div>
        )}
        {!loading && diff && (
          diff.split("\n").map((line, i) => {
            const cls = line.startsWith("@@")
              ? "bg-muted/60 text-muted-foreground"
              : line.startsWith("+++") || line.startsWith("---") || line.startsWith("diff --git") || line.startsWith("index ") || line.startsWith("new file") || line.startsWith("deleted file") || line.startsWith("rename ")
                ? "text-muted-foreground/80"
                : line.startsWith("+")
                  ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"
                  : line.startsWith("-")
                    ? "bg-rose-500/10 text-rose-700 dark:text-rose-400"
                    : "";
            return <div key={i} className={`px-4 whitespace-pre-wrap break-all ${cls}`}>{line || " "}</div>;
          })
        )}
      </div>
    </div>
  );
}

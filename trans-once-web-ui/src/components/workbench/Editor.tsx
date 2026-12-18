// 工作台编辑器——文本查看/编辑/保存（textarea 起步，CodeMirror 留迭代 2.5）。
// 截断文件（>256 KB）只读：保存整段会把截断内容当全文写回，必须禁止。
import { useEffect, useState } from "react";
import { FileCode2, Save, X, Loader2, TriangleAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "../../services/api";

export function Editor({ tid, path, onClose, root, reloadKey = 0, hidden = false }: { tid: string; path: string | null; onClose: () => void; root?: string; /** 变化时强制重新拉取磁盘内容（Agent 覆盖写入当前打开文件时触发） */ reloadKey?: number; /** keep-alive 隐藏（tab 切走）：DOM 保留不卸载，编辑状态/滚动位不丢 */ hidden?: boolean }) {
  const [content, setContent] = useState("");
  const [original, setOriginal] = useState("");
  const [truncated, setTruncated] = useState(false);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!path) return;
    setLoading(true);
    setError(null);
    api.workspace.file(tid, path, root)
      .then((f) => {
        setContent(f.content);
        setOriginal(f.content);
        setTruncated(f.truncated);
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
  }, [tid, path, root, reloadKey]);

  const dirty = content !== original;

  const save = async () => {
    if (!path || truncated || saving || !dirty) return;
    setSaving(true);
    setError(null);
    try {
      await api.workspace.saveFile(tid, path, content, root);
      setOriginal(content);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  if (!path) {
    return (
      <div hidden={hidden} className="flex-1 flex flex-col items-center justify-center gap-2 text-muted-foreground">
        <FileCode2 className="w-10 h-10 text-muted-foreground/40" />
        <p className="text-sm">在左侧文件树选择文件打开</p>
      </div>
    );
  }

  return (
    <div hidden={hidden} className="flex-1 min-w-0 flex flex-col">
      <div className="px-3 py-2 border-b flex items-center gap-2 shrink-0">
        <FileCode2 className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
        <p className="text-xs font-medium truncate flex-1" title={path}>{path}</p>
        {dirty && !truncated && <span className="text-[10px] text-amber-600 shrink-0">未保存</span>}
        <Button variant="ghost" size="icon" className="h-6 w-6" title="关闭" onClick={onClose}>
          <X className="w-3.5 h-3.5" />
        </Button>
      </div>

      {truncated && (
        <div className="px-3 py-1.5 bg-amber-50 dark:bg-amber-950/30 border-b text-[11px] text-amber-900 dark:text-amber-200 flex items-center gap-1.5 shrink-0">
          <TriangleAlert className="w-3.5 h-3.5 shrink-0" />
          文件超过 256 KB，仅显示前 256 KB——已切换为只读，完整内容请下载或在工作区用命令处理。
        </div>
      )}

      {error && <div className="mx-3 my-1 text-[11px] text-destructive bg-destructive/10 rounded px-2 py-1">{error}</div>}

      {loading ? (
        <div className="flex-1 flex items-center justify-center text-muted-foreground">
          <Loader2 className="w-5 h-5 animate-spin" />
        </div>
      ) : (
        <textarea
          value={content}
          readOnly={truncated}
          onChange={(e) => setContent(e.target.value)}
          onKeyDown={(e) => {
            if ((e.metaKey || e.ctrlKey) && e.key === "s") { e.preventDefault(); void save(); }
          }}
          spellCheck={false}
          className="flex-1 resize-none outline-none bg-background p-4 font-mono text-[13px] leading-relaxed"
        />
      )}

      <div className="px-3 py-2 border-t flex items-center gap-2 shrink-0">
        <p className="text-[10px] text-muted-foreground flex-1">
          {content.length.toLocaleString()} 字符 · {truncated ? "只读（截断）" : "⌘S 保存"}
        </p>
        <Button size="sm" className="h-7 text-xs" disabled={truncated || !dirty || saving} onClick={() => void save()}>
          {saving ? <Loader2 className="w-3.5 h-3.5 mr-1 animate-spin" /> : <Save className="w-3.5 h-3.5 mr-1" />}
          保存
        </Button>
      </div>
    </div>
  );
}

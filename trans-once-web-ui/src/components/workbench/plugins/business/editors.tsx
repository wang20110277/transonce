// 业务工作台编辑器集合——按文件类别路由到对应查看/编辑器：
// - text/markdown：复用文本读写接口在线编辑（markdown 带预览切换）；
// - image：blob 预览 + 缩放/旋转/翻转；
// - audio/video：blob 播放；
// - word/excel/ppt/pdf：结构化查看与在线编辑（officeEditors.tsx，
//   后端 /workspace/doc/read|save + PDF 页渲染）；
// - archive/other：文件信息卡 + 下载。
// 新增编辑器 = editorFor 加分支；格式支持矩阵见 fileTypes.ts。
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  BookOpen, FileText, FileCode2, FileType2, Loader2,
  Presentation, FileSpreadsheet, FileImage, FileAudio, FileVideo,
  FileArchive, File as FileIcon, Eye, Pencil, RotateCw, FlipHorizontal, FlipVertical, Save,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "../../../../services/api";
import { KIND_COLOR, KIND_ICON, KIND_LABEL, fileExt, formatSize, kindOf } from "./fileTypes";
import { EditorHeader, DownloadButton, type EditorProps, type OpenDoc } from "./editorShared";
import { OfficeEditor } from "./officeEditors";

export type { OpenDoc };

export function editorFor(kind: string): string {
  switch (kind) {
    case "text": return "text";
    case "markdown": return "markdown";
    case "image": return "image";
    case "audio": case "video": return "media";
    case "word": return "word";
    case "excel": return "excel";
    case "ppt": return "ppt";
    case "pdf": return "pdf";
    default: return "info"; // archive/other
  }
}

/** 编辑器宿主：按 doc.kind 路由。keep-alive 由外层 hidden 控制。 */
export function EditorHost(props: EditorProps) {
  const { tid, doc, root, onClose, reloadKey } = props;
  const editor = editorFor(doc.kind);
  if (editor === "text") return <TextEditor tid={tid} doc={doc} root={root} onClose={onClose} reloadKey={reloadKey} />;
  if (editor === "markdown") return <MarkdownEditor tid={tid} doc={doc} root={root} onClose={onClose} reloadKey={reloadKey} />;
  if (editor === "image") return <ImageViewer {...props} />;
  if (editor === "media") return <MediaViewer tid={tid} doc={doc} root={root} onClose={onClose} reloadKey={reloadKey} />;
  if (['word','excel','ppt','pdf'].includes(editor)) return <OfficeEditor {...props} />;
  return <FileInfoViewer tid={tid} doc={doc} root={root} onClose={onClose} reloadKey={reloadKey} />;
}

// --- 文本编辑器（txt/json/代码等 UTF-8 文本；复用 /workspace/file 读写） ----

function TextEditor({ tid, doc, root, onClose, reloadKey }: {
  tid: string; doc: OpenDoc; root: string | null; onClose: () => void; reloadKey: number;
}) {
  const [content, setContent] = useState("");
  const [original, setOriginal] = useState("");
  const [truncated, setTruncated] = useState(false);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setLoading(true);
    setError(null);
    api.workspace.file(tid, doc.path, root || undefined)
      .then((f) => { setContent(f.content); setOriginal(f.content); setTruncated(f.truncated); })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
  }, [tid, doc.path, root, reloadKey]);

  const dirty = content !== original && !truncated;
  const save = () => {
    if (!dirty || saving) return;
    setSaving(true);
    setError(null);
    api.workspace.saveFile(tid, doc.path, content, root || undefined)
      .then(() => setOriginal(content))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setSaving(false));
  };

  return (
    <div className="flex-1 min-w-0 flex flex-col">
      <EditorHeader
        doc={doc} icon={FileCode2} color={KIND_COLOR.text} onClose={onClose}
        extra={
          <>
            {dirty && <span className="text-[10px] text-amber-600 shrink-0">未保存</span>}
            <Button variant="ghost" size="sm" className="h-6 px-2 text-[11px]" disabled={!dirty || saving} onClick={save}>
              {saving ? <Loader2 className="w-3 h-3 animate-spin" /> : "保存"}
            </Button>
            <DownloadButton tid={tid} doc={doc} root={root} />
          </>
        }
      />
      {truncated && (
        <div className="px-3 py-1.5 bg-amber-50 dark:bg-amber-950/30 border-b text-[11px] text-amber-900 dark:text-amber-200 shrink-0">
          文件超过 256 KB，仅显示前 256 KB——已切换为只读。
        </div>
      )}
      {error && <div className="mx-3 my-1 text-[11px] text-destructive bg-destructive/10 rounded px-2 py-1">{error}</div>}
      {loading ? (
        <div className="flex-1 flex items-center justify-center text-muted-foreground"><Loader2 className="w-5 h-5 animate-spin" /></div>
      ) : (
        <textarea
          value={content}
          onChange={(e) => setContent(e.target.value)}
          spellCheck={false}
          className="flex-1 min-h-0 w-full resize-none bg-background px-4 py-3 font-mono text-xs leading-relaxed outline-none"
        />
      )}
    </div>
  );
}

// --- Markdown 编辑器（编辑 + 预览双模式；预览用轻量渲染，不引依赖） --------

/** 极简 markdown → HTML（标题/粗斜体/代码/列表/链接/引用；XSS 转义先行）。 */
function mdToHtml(md: string): string {
  const esc = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const lines = esc(md).split("\n");
  const out: string[] = [];
  let inCode = false, inList = false;
  for (const line of lines) {
    if (line.startsWith("```")) { inCode = !inCode; out.push(inCode ? '<pre class="bg-muted rounded p-2 my-2 text-xs overflow-auto">' : "</pre>"); continue; }
    if (inCode) { out.push(line); continue; }
    const li = line.match(/^[-*]\s+(.*)/);
    if (li) { if (!inList) { out.push('<ul class="list-disc pl-5 my-1">'); inList = true; } out.push(`<li>${li[1]}</li>`); continue; }
    if (inList) { out.push("</ul>"); inList = false; }
    const h = line.match(/^(#{1,4})\s+(.*)/);
    if (h) {
      const sizes = ["text-xl font-bold mt-3", "text-lg font-bold mt-3", "text-base font-semibold mt-2", "text-sm font-semibold mt-2"];
      out.push(`<p class="${sizes[h[1].length - 1]}">${h[2]}</p>`);
      continue;
    }
    if (line.startsWith("&gt;")) { out.push(`<blockquote class="border-l-2 border-muted-foreground/40 pl-3 my-1 text-muted-foreground">${line.slice(4)}</blockquote>`); continue; }
    if (!line.trim()) { out.push('<p class="h-2"></p>'); continue; }
    let html = line
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/\*(.+?)\*/g, "<em>$1</em>")
      .replace(/`(.+?)`/g, '<code class="bg-muted rounded px-1 text-[11px]">$1</code>')
      .replace(/\[(.+?)\]\((.+?)\)/g, '<a class="text-primary underline" href="$2" target="_blank" rel="noreferrer">$1</a>');
    out.push(`<p class="leading-relaxed">${html}</p>`);
  }
  if (inList) out.push("</ul>");
  return out.join("\n");
}

function MarkdownEditor({ tid, doc, root, onClose, reloadKey }: {
  tid: string; doc: OpenDoc; root: string | null; onClose: () => void; reloadKey: number;
}) {
  const [content, setContent] = useState("");
  const [original, setOriginal] = useState("");
  const [mode, setMode] = useState<"edit" | "preview">("edit");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setLoading(true);
    setError(null);
    api.workspace.file(tid, doc.path, root || undefined)
      .then((f) => { setContent(f.content); setOriginal(f.content); })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
  }, [tid, doc.path, root, reloadKey]);

  const dirty = content !== original;
  const save = () => {
    if (!dirty || saving) return;
    setSaving(true);
    setError(null);
    api.workspace.saveFile(tid, doc.path, content, root || undefined)
      .then(() => setOriginal(content))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setSaving(false));
  };

  const html = useMemo(() => mdToHtml(content), [content]);

  return (
    <div className="flex-1 min-w-0 flex flex-col">
      <EditorHeader
        doc={doc} icon={FileType2} color={KIND_COLOR.markdown} onClose={onClose}
        extra={
          <>
            {dirty && <span className="text-[10px] text-amber-600 shrink-0">未保存</span>}
            <div className="flex items-center rounded-lg border p-0.5">
              <Button variant="ghost" size="icon" className={`h-5 w-5 ${mode === "edit" ? "bg-muted" : ""}`} title="编辑" onClick={() => setMode("edit")}>
                <Pencil className="w-3 h-3" />
              </Button>
              <Button variant="ghost" size="icon" className={`h-5 w-5 ${mode === "preview" ? "bg-muted" : ""}`} title="预览" onClick={() => setMode("preview")}>
                <Eye className="w-3 h-3" />
              </Button>
            </div>
            <Button variant="ghost" size="sm" className="h-6 px-2 text-[11px]" disabled={!dirty || saving} onClick={save}>
              {saving ? <Loader2 className="w-3 h-3 animate-spin" /> : "保存"}
            </Button>
            <DownloadButton tid={tid} doc={doc} root={root} />
          </>
        }
      />
      {error && <div className="mx-3 my-1 text-[11px] text-destructive bg-destructive/10 rounded px-2 py-1">{error}</div>}
      {loading ? (
        <div className="flex-1 flex items-center justify-center text-muted-foreground"><Loader2 className="w-5 h-5 animate-spin" /></div>
      ) : mode === "edit" ? (
        <textarea
          value={content}
          onChange={(e) => setContent(e.target.value)}
          spellCheck={false}
          className="flex-1 min-h-0 w-full resize-none bg-background px-4 py-3 font-mono text-xs leading-relaxed outline-none"
        />
      ) : (
        <div className="flex-1 min-h-0 overflow-auto px-6 py-4 text-sm" dangerouslySetInnerHTML={{ __html: html }} />
      )}
    </div>
  );
}

// --- 图片查看器（blob 预览 + 缩放/适应 + 旋转/翻转 + 另存副本） --------------

function ImageViewer({ tid, doc, root, onClose, reloadKey }: EditorProps) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [zoom, setZoom] = useState(1);
  const [fit, setFit] = useState(true);
  const [rotation, setRotation] = useState(0);
  const [flipH, setFlipH] = useState(false);
  const [flipV, setFlipV] = useState(false);
  const [natural, setNatural] = useState<{ w: number; h: number } | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);


  useEffect(() => {
    let objectUrl: string | null = null;
    setFailed(false);
    setError(null);
    setUrl(null);
    let active = true;
    setNatural(null);
    setZoom(1);
    setFit(true);
    setRotation(0);
    setFlipH(false);
    setFlipV(false);
    api.workspace.rawBlob(tid, doc.path, root || undefined)
      .then((u) => { if (!active) return URL.revokeObjectURL(u); objectUrl = u; setUrl(u); })
      .catch((e) => { if (active) { setFailed(true); setError(e instanceof Error ? e.message : String(e)); } });
    return () => { active = false; if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [tid, doc.path, root, reloadKey]);

  const zoomBy = (delta: number) => {
    setFit(false);
    setZoom((z) => Math.min(8, Math.max(0.1, Math.round((z + delta) * 100) / 100)));
  };
  const canSave = ['png','jpg','jpeg'].includes(fileExt(doc.name));
  const edited = rotation % 360 !== 0 || flipH || flipV;

  const save = () => {
    if (!edited || saving || !url || !canSave) return;
    setSaving(true);
    setError(null);
    const img = new Image();
    img.onload = () => {
      const w = img.naturalWidth, h = img.naturalHeight;
      const swap = rotation === 90 || rotation === 270;
      const cw = swap ? h : w, ch = swap ? w : h;
      const canvas = document.createElement("canvas");
      canvas.width = cw;
      canvas.height = ch;
      const ctx = canvas.getContext("2d");
      if (!ctx) {
        setSaving(false);
        setError("无法创建画布");
        return;
      }
      // 与预览一致的变换顺序：旋转后按图片自身轴翻转（CSS transform 右结合）。
      ctx.translate(cw / 2, ch / 2);
      ctx.rotate((rotation * Math.PI) / 180);
      ctx.scale(flipH ? -1 : 1, flipV ? -1 : 1);
      ctx.drawImage(img, -w / 2, -h / 2);
      const ext = fileExt(doc.name);
      const mime = ext === "jpg" || ext === "jpeg" ? "image/jpeg" : "image/png";
      canvas.toBlob((blob) => {
        if (!blob) {
          setSaving(false);
          setError("图片编码失败");
          return;
        }
        const copy = document.createElement('a');
        copy.href = URL.createObjectURL(blob);
        copy.download = `副本-${doc.name}`;
        copy.click();
        setTimeout(() => URL.revokeObjectURL(copy.href), 5000);
        setSaving(false);
      }, mime, 0.95);
    };
    img.onerror = () => {
      setSaving(false);
      setError("图片读取失败");
    };
    img.src = url;
  };

  const Icon = KIND_ICON.image;
  const transform = [
    fit ? "" : `scale(${zoom})`,
    rotation ? `rotate(${rotation}deg)` : "",
    flipH || flipV ? `scale(${flipH ? -1 : 1}, ${flipV ? -1 : 1})` : "",
  ].filter(Boolean).join(" ") || undefined;

  return (
    <div className="flex-1 min-w-0 flex flex-col">
      <EditorHeader
        doc={doc} icon={Icon} color={KIND_COLOR.image} onClose={onClose}
        extra={
          <>
            <Button variant="ghost" size="sm" className="h-6 px-2 text-[11px]" title="缩小" onClick={() => zoomBy(-0.25)}>−</Button>
            <span className="text-[10px] text-muted-foreground w-10 text-center">{Math.round(zoom * 100)}%</span>
            <Button variant="ghost" size="sm" className="h-6 px-2 text-[11px]" title="放大" onClick={() => zoomBy(0.25)}>＋</Button>
            <Button variant="ghost" size="sm" className="h-6 px-2 text-[11px]" title="适应窗口" onClick={() => { setFit(true); setZoom(1); }}>适应</Button>
            <Button variant="ghost" size="icon" className="h-6 w-6" title="顺时针旋转 90°" onClick={() => setRotation((r) => (r + 90) % 360)}>
              <RotateCw className="w-3 h-3" />
            </Button>
            <Button variant="ghost" size="icon" className={`h-6 w-6 ${flipH ? "bg-muted" : ""}`} title="水平翻转" onClick={() => setFlipH((v) => !v)}>
              <FlipHorizontal className="w-3 h-3" />
            </Button>
            <Button variant="ghost" size="icon" className={`h-6 w-6 ${flipV ? "bg-muted" : ""}`} title="垂直翻转" onClick={() => setFlipV((v) => !v)}>
              <FlipVertical className="w-3 h-3" />
            </Button>
            {canSave && <Button variant="ghost" size="sm" className="h-6 px-2 text-[11px]" disabled={!edited || saving} title="下载旋转或翻转后的副本" onClick={save}>
              {saving ? <Loader2 className="w-3 h-3 animate-spin" /> : <Save className="w-3 h-3" />} 另存
            </Button>}
            <DownloadButton tid={tid} doc={doc} root={root} />
          </>
        }
      />
      {error && <div className="mx-3 my-1 text-[11px] text-destructive bg-destructive/10 rounded px-2 py-1 shrink-0">{error}</div>}
      <div className="flex-1 min-h-0 overflow-auto flex items-center justify-center bg-zinc-100 dark:bg-zinc-900 p-4">
        {failed ? (
          <p className="text-xs text-muted-foreground">图片加载失败{error ? `：${error}` : ""}</p>
        ) : url ? (
          <img
            src={url}
            alt={doc.name}
            onError={() => setFailed(true)}
            onLoad={(e) => setNatural({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight })}
            style={{ transform }}
            className={`${fit ? "max-w-full max-h-full" : "max-w-none max-h-none"} object-contain transition-transform`}
          />
        ) : (
          <Loader2 className="w-5 h-5 animate-spin text-muted-foreground" />
        )}
      </div>
      {natural && (
        <div className="px-3 py-1 text-[10px] text-muted-foreground border-t shrink-0">
          {natural.w} × {natural.h} px{edited && canSave ? " · 已旋转/翻转，可另存副本" : ""}
        </div>
      )}
    </div>
  );
}

// --- 音视频播放器 -----------------------------------------------------------

function MediaViewer({ tid, doc, root, onClose, reloadKey }: {
  tid: string; doc: OpenDoc; root: string | null; onClose: () => void; reloadKey: number;
}) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const isVideo = doc.kind === "video";
  const Icon = isVideo ? KIND_ICON.video : KIND_ICON.audio;

  useEffect(() => {
    let objectUrl: string | null = null;
    setFailed(false);
    api.workspace.rawBlob(tid, doc.path, root || undefined)
      .then((u) => { objectUrl = u; setUrl(u); })
      .catch(() => setFailed(true));
    return () => { if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [tid, doc.path, root, reloadKey]);

  return (
    <div className="flex-1 min-w-0 flex flex-col">
      <EditorHeader doc={doc} icon={Icon} color={isVideo ? KIND_COLOR.video : KIND_COLOR.audio} onClose={onClose}
        extra={<DownloadButton tid={tid} doc={doc} root={root} />} />
      <div className="flex-1 min-h-0 flex items-center justify-center bg-zinc-100 dark:bg-zinc-900 p-4">
        {failed ? (
          <p className="text-xs text-muted-foreground">媒体加载失败（编码可能不受浏览器支持）</p>
        ) : url ? (
          isVideo
            ? <video controls src={url} className="max-w-full max-h-full" />
            : <audio controls src={url} className="w-full max-w-md" />
        ) : (
          <Loader2 className="w-5 h-5 animate-spin text-muted-foreground" />
        )}
      </div>
    </div>
  );
}

// --- 文件信息卡（word/excel/ppt/pdf/archive/other——V1 预览边界） ------------

const INFO_ICON: Record<string, typeof FileIcon> = {
  word: FileText, excel: FileSpreadsheet, ppt: Presentation, pdf: BookOpen,
  image: FileImage, audio: FileAudio, video: FileVideo, archive: FileArchive, other: FileIcon,
};

function FileInfoViewer({ tid, doc, root, onClose, reloadKey }: {
  tid: string; doc: OpenDoc; root: string | null; onClose: () => void; reloadKey: number;
}) {
  const [meta, setMeta] = useState<{ size: number; modified: string } | null>(null);
  const Icon = INFO_ICON[doc.kind] ?? FileIcon;
  const color = KIND_COLOR[doc.kind] ?? KIND_COLOR.other;

  // 从目录树接口拿不到单文件元数据——用 tree 父目录查（小目录开销可忽略）。
  useEffect(() => {
    const dir = doc.path.includes("/") ? doc.path.slice(0, doc.path.lastIndexOf("/")) : "";
    api.workspace.tree(tid, dir, root || undefined)
      .then((r) => {
        const hit = r.entries.find((e) => e.name === doc.name);
        setMeta(hit ? { size: hit.size ?? 0, modified: hit.modified } : null);
      })
      .catch(() => setMeta(null));
  }, [tid, doc.path, doc.name, root, reloadKey]);

  const kindLabel = KIND_LABEL[doc.kind] ?? "文件";
  const ext = fileExt(doc.name).toUpperCase();

  return (
    <div className="flex-1 min-w-0 flex flex-col">
      <EditorHeader doc={doc} icon={Icon} color={color} onClose={onClose}
        extra={<DownloadButton tid={tid} doc={doc} root={root} />} />
      <div className="flex-1 min-h-0 flex items-center justify-center p-6">
        <div className="w-full max-w-sm rounded-xl border bg-card p-6 flex flex-col items-center gap-3 text-center">
          <Icon className={`w-14 h-14 ${color}`} />
          <p className="text-sm font-medium break-all">{doc.name}</p>
          <p className="text-xs text-muted-foreground">{ext || kindLabel} · {kindLabel}</p>
          {meta && (
            <p className="text-[11px] text-muted-foreground">
              {formatSize(meta.size)} · {new Date(meta.modified).toLocaleString("zh-CN", { hour12: false })}
            </p>
          )}
          <p className="text-[11px] text-muted-foreground/80 leading-relaxed mt-1">
            {doc.kind === "pdf"
              ? "PDF 在线阅读与批注将在后续版本提供，当前可下载查看。"
              : doc.kind === "archive"
                ? "压缩包在线解压将在后续版本提供，当前可下载后本地解压。"
                : "Office 在线编辑将在文档服务接入后开放，当前可下载后用本地 Office/WPS 打开。"}
          </p>
          <DownloadButton tid={tid} doc={doc} root={root} />
        </div>
      </div>
    </div>
  );
}

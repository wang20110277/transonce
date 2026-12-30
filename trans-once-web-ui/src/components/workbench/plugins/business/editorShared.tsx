// 业务工作台编辑器公共件——OpenDoc 类型、编辑器公共头部、下载按钮。
// 独立成文件避免 editors.tsx 与 officeEditors.tsx 互相引用。
import type { ComponentType, ReactNode } from "react";
import { Download } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "../../../../services/api";
import type { FileKind } from "./fileTypes";

/** 单个打开文档的状态（DocumentTabs 渲染 + EditorHost 路由）。 */
export interface OpenDoc {
  path: string;
  name: string;
  kind: FileKind;
}

/** 各编辑器组件的共同入参。 */
export interface EditorProps {
  tid: string;
  doc: OpenDoc;
  root: string | null;
  onClose: () => void;
  reloadKey: number;
  dirtyPaths: Set<string>;
}

/** 编辑器公共头部（路径 + 关闭；各编辑器在右侧追加自己的动作）。 */
export function EditorHeader({ doc, icon: Icon, color, extra, onClose }: {
  doc: OpenDoc;
  icon: ComponentType<{ className?: string }>;
  color: string;
  extra?: ReactNode;
  onClose: () => void;
}) {
  return (
    <div className="h-9 px-3 flex items-center gap-2 border-b shrink-0">
      <Icon className={`w-3.5 h-3.5 shrink-0 ${color}`} />
      <p className="text-xs font-medium truncate flex-1" title={doc.path}>{doc.name}</p>
      {extra}
      <Button variant="ghost" size="icon" className="h-6 w-6" title="关闭" onClick={onClose}>
        <span className="text-xs leading-none">×</span>
      </Button>
    </div>
  );
}

/** 下载按钮（raw 端点带认证拉取 blob 后触发浏览器下载）。 */
export function DownloadButton({ tid, doc, root }: { tid: string; doc: OpenDoc; root: string | null }) {
  return (
    <Button
      variant="ghost" size="sm" className="h-6 px-2 text-[11px]"
      title="下载此文件"
      onClick={() => {
        const a = document.createElement("a");
        a.href = api.workspace.rawUrl(tid, doc.path, root || undefined, true);
        a.download = doc.name;
        // 带认证：走 fetch → blob → 触发下载（rawUrl 直连无 Authorization 头）。
        api.workspace.rawBlob(tid, doc.path, root || undefined)
          .then((url) => {
            a.href = url;
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(() => URL.revokeObjectURL(url), 5000);
          })
          .catch(() => {});
      }}
    >
      <Download className="w-3 h-3" /> 下载
    </Button>
  );
}

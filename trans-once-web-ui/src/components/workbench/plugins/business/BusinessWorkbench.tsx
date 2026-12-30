// 业务工作台插件——「文件目录树 + 文件首页 + 多标签编辑器」三栏布局。
// 面向业务人员：展示工作目录下全部文件（不按类型过滤），按扩展名路由到
// 对应的文档编辑器或媒体查看器。
// 聊天动作：file（Agent 落盘提示）→ 刷新目录树。
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Menu } from "@base-ui/react/menu";
import { Briefcase, FolderOpen, PanelLeftOpen } from "lucide-react";
import { Button } from "@/components/ui/button";
import { BusinessFileExplorer } from "./BusinessFileExplorer";
import { FileManager } from "./FileManager";
import { EditorHost, type OpenDoc } from "./editors";
import { kindOf } from "./fileTypes";
import type { WorkbenchContext, WorkbenchPlugin } from "../../host/types";

const TAB_STORAGE_KEY = "transonce.localworkbench.business.tab";

/** 左侧目录树折叠态持久化。 */
const TREE_COLLAPSED_KEY = "transonce.localworkbench.business.treeCollapsed";

function BusinessWorkbenchComponent({ ctx }: { ctx: WorkbenchContext }) {
  const { tid, workdir, refreshKey } = ctx;
  const [treeCollapsed, setTreeCollapsed] = useState(() => localStorage.getItem(TREE_COLLAPSED_KEY) === "1");
  // 当前浏览目录（文件首页面包屑；目录树始终从根展示）。
  const [browseDir, setBrowseDir] = useState("");
  // 打开的文档标签（多标签；keep-alive 由 hidden 控制）。
  const [dirtyPaths] = useState(() => new Set<string>());
  const [docs, setDocs] = useState<OpenDoc[]>([]);
  const [activeDocPath, setActiveDocPath] = useState<string | null>(null);
  // Agent 落盘 → refreshKey 变化 → 编辑器重拉磁盘内容（reloadKey 透传）。
  const [reloadKey, setReloadKey] = useState(0);
  useEffect(() => { setReloadKey((k) => k + 1); }, [refreshKey]);

  useEffect(() => {
    localStorage.setItem(TREE_COLLAPSED_KEY, treeCollapsed ? "1" : "0");
  }, [treeCollapsed]);

  // 工作目录切换：复位全部状态。
  useEffect(() => {
    setBrowseDir("");
    dirtyPaths.clear();
    setDocs([]);
    setActiveDocPath(null);
    localStorage.removeItem(TAB_STORAGE_KEY);
  }, [tid, workdir]);

  const openFile = (path: string) => {
    const name = path.includes("/") ? path.slice(path.lastIndexOf("/") + 1) : path;
    setDocs((prev) => {
      if (prev.some((d) => d.path === path)) return prev;
      return [...prev, { path, name, kind: kindOf(name) }];
    });
    setActiveDocPath(path);
  };

  const closeDoc = (path: string) => {
    if (dirtyPaths.has(path) && !window.confirm(`${path} 尚未保存，放弃修改并关闭？`)) return;
    dirtyPaths.delete(path);
    setDocs((prev) => {
      const next = prev.filter((d) => d.path !== path);
      if (activeDocPath === path) setActiveDocPath(next.length ? next[next.length - 1].path : null);
      return next;
    });
  };

  return (
    <div className="flex-1 min-h-0 min-w-0 flex flex-col">
      {/* 头部：与 dev 工作台同高（h-9），切换器/页签在同一水平线上 */}
      <div className="h-9 px-3 flex items-center gap-2 border-b shrink-0">
        <Briefcase className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
        <p className="text-[13px] font-semibold shrink-0">业务工作台</p>
        <DocumentTabs docs={docs} active={activeDocPath} select={setActiveDocPath} close={closeDoc} />
      </div>

      <div className="flex-1 min-h-0 flex">
        {/* 左栏：文件目录树（可折叠） */}
        {treeCollapsed ? (
          <div className="shrink-0 border-r p-1">
            <Button variant="ghost" size="icon" className="h-7 w-7" title="展开文件目录" aria-label="展开文件目录" onClick={() => setTreeCollapsed(false)}>
              <PanelLeftOpen className="w-4 h-4" />
            </Button>
          </div>
        ) : (
          <div className="w-[240px] shrink-0 border-r flex flex-col">
            <BusinessFileExplorer
              tid={tid}
              root={workdir}
              activePath={activeDocPath}
              onCollapse={() => setTreeCollapsed(true)}
              onOpenFile={openFile}
              refreshKey={refreshKey}
            />
          </div>
        )}

        {/* 右侧：无打开文档 → 文件首页；有 → 编辑器（keep-alive hidden） */}
        {docs.length === 0 ? (
          <FileManager
            tid={tid}
            root={workdir}
            onOpenFile={openFile}
            onOpenDir={setBrowseDir}
            refreshKey={refreshKey}
          />
        ) : (
          <div className="flex-1 min-w-0 flex flex-col">
            {docs.map((d) => (
              <div key={d.path} hidden={d.path !== activeDocPath} className="flex-1 min-h-0 flex">
                <EditorHost
                  tid={tid}
                  doc={d}
                  root={workdir}
                  onClose={() => closeDoc(d.path)}
                  dirtyPaths={dirtyPaths}
                  reloadKey={reloadKey}
                />
              </div>
            ))}
          </div>
        )}
      </div>

      {/* browseDir 目前与首页浏览根一致（首页固定浏览工作目录根）；保留状态
          供后续目录下钻迭代。消除未使用告警的同时保留语义。 */}
      <span className="hidden">{browseDir}</span>
      <FolderOpen className="hidden" />
    </div>
  );
}

function DocumentTabs({ docs, active, select, close }: {
  docs: OpenDoc[];
  active: string | null;
  select: (path: string) => void;
  close: (path: string) => void;
}) {
  const bar = useRef<HTMLDivElement>(null);
  const measure = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState<Set<string>>(new Set());

  useLayoutEffect(() => {
    const host = bar.current!;
    const strip: HTMLDivElement = measure.current!;
    const update = () => {
      const width = host.clientWidth;
      const widths = Array.from(strip.children, el => el.getBoundingClientRect().width);
      const shown = new Set<string>();
      if (strip.getBoundingClientRect().width <= width) {
        docs.forEach(d => shown.add(d.path));
      } else {
        // 预留 >> 和间距。优先保证选中的文档可见，渲染时仍按打开顺序排列。
        let left = width - 28;
        const current = docs.findIndex(d => d.path === active);
        if (current >= 0 && left >= 60) {
          shown.add(docs[current].path);
          left -= widths[current] + 4;
        }
        for (let i = 0; i < docs.length; i++) {
          if (i === current) continue;
          if (widths[i] + 4 > left) break;
          shown.add(docs[i].path);
          left -= widths[i] + 4;
        }
      }
      setVisible(shown);
    };
    const observer = new ResizeObserver(update);
    observer.observe(host);
    observer.observe(strip);
    update();
    return () => observer.disconnect();
  }, [docs, active]);

  const remaining = docs.filter(d => !visible.has(d.path));
  const tab = 'flex min-w-0 items-center gap-1 rounded-md pl-2 pr-1 text-xs whitespace-nowrap';
  return (
    <div ref={bar} className="relative flex min-w-0 flex-1 items-center gap-[4px] overflow-hidden">
      {/* 独立测量完整标签宽度，避免菜单的出现反过来影响测量。 */}
      <div ref={measure} aria-hidden="true" className="invisible absolute flex w-max gap-[4px]">
        {docs.map(d => <span key={d.path} className={tab}><span className="max-w-40 truncate">{d.name}</span><span className="w-4" /></span>)}
      </div>
      {docs.filter(d => visible.has(d.path)).map(d => (
        <div key={d.path} className={`${tab} ${active === d.path ? 'bg-primary/10 text-foreground' : 'text-muted-foreground hover:bg-muted'}`}>
          <button className="max-w-40 truncate py-1" title={d.path} aria-pressed={active === d.path} onClick={() => select(d.path)}>{d.name}</button>
          <button className="w-4 shrink-0 rounded hover:bg-foreground/10" aria-label={`关闭 ${d.name}`} onClick={() => close(d.path)}>×</button>
        </div>
      ))}
      {remaining.length > 0 && (
        <Menu.Root>
          <Menu.Trigger className="h-6 w-[28px] shrink-0 rounded text-xs hover:bg-muted data-[popup-open]:bg-muted" aria-label={`查看其余 ${remaining.length} 个文档`} title="更多文档">&gt;&gt;</Menu.Trigger>
          <Menu.Portal>
            <Menu.Positioner align="end" sideOffset={5} className="z-50">
              <Menu.Popup className="max-h-[min(20rem,var(--available-height))] max-w-[min(22rem,90vw)] min-w-40 overflow-y-auto rounded-md border bg-popover p-1 text-popover-foreground shadow-md">
                {remaining.map(d => (
                  <Menu.Item key={d.path} title={d.path} onClick={() => select(d.path)} className="cursor-pointer truncate rounded px-2 py-1.5 text-xs outline-none data-[highlighted]:bg-muted">
                    <span className={active === d.path ? 'font-semibold text-primary' : ''}>{d.name}</span>
                    {d.path !== d.name && <span className="ml-2 text-muted-foreground">{d.path.slice(0, -d.name.length)}</span>}
                  </Menu.Item>
                ))}
              </Menu.Popup>
            </Menu.Positioner>
          </Menu.Portal>
        </Menu.Root>
      )}
    </div>
  );
}

export const BusinessWorkbench: WorkbenchPlugin = {
  id: "business",
  label: "业务工作台",
  description: "文件管理（全部类型目录树/列表/网格）、文本与 Markdown 编辑、图片与音视频预览、Office 内容编辑、PDF 分页阅读——业务文档的工作台（内置）。",
  icon: Briefcase,
  builtin: true,
  component: BusinessWorkbenchComponent,
};

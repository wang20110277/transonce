// 本地工作台——独立全屏三栏形态：
//   左栏 = 平台菜单 + 对话历史；中栏 = Agent 对话框；右栏 = Studio 工作台。
// 「本地」= 平台服务器本机工作区；远程 DevOps 外壳不在此渲染，
// 通过 onNavigate / onExit 跳回远程视图。
import { useState } from "react";
import { Rocket, ArrowLeft, Plus, MessageSquare, Monitor, FileCode2, Eye, Upload, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Modal } from "../components/TeamSelect";
import { ChatPanel } from "../components/chat/ChatPanel";
import { FileTree } from "../components/workbench/FileTree";
import { Editor } from "../components/workbench/Editor";
import { Preview } from "../components/workbench/Preview";
import { api } from "../services/api";
import { NAV, type ViewId } from "../lib/nav";
import { can, useSession } from "../lib/session";
import { refreshWorkspace } from "../lib/store";
import { useChatSession } from "../lib/useChatSession";

export function LocalWorkbench({
  onExit,
  onNavigate,
}: {
  onExit: () => void;
  onNavigate: (v: ViewId) => void;
}) {
  const tenant = useSession((s) => s.currentTenant);
  const user = useSession((s) => s.user);
  const tid = tenant?.tenant.id ?? null;
  const session = useChatSession(tid);
  const { conversations, activeId, agent, newConversation, openConversation } = session;
  const [tab, setTab] = useState<"editor" | "preview">("editor");
  const [activePath, setActivePath] = useState<string | null>(null);
  const [previewPath, setPreviewPath] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);
  const [publish, setPublish] = useState<{ path: string; isDir: boolean; name: string } | null>(null);
  const [publishing, setPublishing] = useState(false);
  const [publishError, setPublishError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const openPublish = (path: string, isDir: boolean) => {
    const base = path.split("/").pop() ?? path;
    const stamp = new Date();
    const pad = (n: number) => String(n).padStart(2, "0");
    const suffix = `${stamp.getFullYear()}${pad(stamp.getMonth() + 1)}${pad(stamp.getDate())}-${pad(stamp.getHours())}${pad(stamp.getMinutes())}`;
    setPublishError(null);
    setPublish({ path, isDir, name: isDir ? `${base}-${suffix}.zip` : base });
  };

  const doPublish = async () => {
    if (!publish || publishing) return;
    setPublishing(true);
    setPublishError(null);
    try {
      const artifact = await api.workspace.publish(tid ?? "", publish.path, publish.name || undefined);
      setPublish(null);
      setToast(`已上传「${artifact.name}」到远程制品仓`);
      setTimeout(() => setToast(null), 3500);
      await refreshWorkspace();
    } catch (e) {
      setPublishError(e instanceof Error ? e.message : String(e));
    } finally {
      setPublishing(false);
    }
  };

  if (!tenant || !user) return null;

  const groups = NAV.map((g) => ({ ...g, items: g.items.filter((i) => can(i.perm)) })).filter((g) => g.items.length);

  return (
    <>
    <div className="fixed inset-0 z-40 hidden lg:flex bg-background text-foreground">
      {/* 左栏：菜单 + 对话历史 */}
      <aside className="w-[264px] bg-card border-r flex flex-col shrink-0">
        <div className="h-16 px-5 flex items-center gap-2.5 border-b shrink-0">
          <div className="w-9 h-9 rounded-xl bg-primary text-primary-foreground flex items-center justify-center shadow-lg shadow-primary/20">
            <Rocket className="w-4.5 h-4.5" />
          </div>
          <div className="min-w-0 flex-1">
            <p className="font-bold tracking-tight leading-tight">本地工作台</p>
            <p className="text-[10px] text-muted-foreground truncate">{tenant.tenant.name} · 本地开发模式</p>
          </div>
          <Button variant="ghost" size="icon" className="h-8 w-8" title="返回远程协作平台" onClick={onExit}>
            <ArrowLeft className="w-4 h-4" />
          </Button>
        </div>

        <nav className="px-3 py-3 space-y-4 shrink-0 overflow-auto">
          {groups.map((g) => (
            <div key={g.group}>
              <p className="px-2 mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/70">{g.group}</p>
              <div className="space-y-0.5">
                {g.items.map((item) => (
                  <button
                    key={item.id}
                    onClick={() => (item.id === "local" ? undefined : onNavigate(item.id))}
                    className={`w-full flex items-center gap-2.5 rounded-md px-2.5 py-2 text-sm transition-colors ${item.id === "local" ? "bg-primary text-primary-foreground shadow-sm" : "hover:bg-muted text-muted-foreground hover:text-foreground"}`}
                  >
                    <item.icon className="w-4 h-4 shrink-0" />
                    <span className="flex-1 text-left">{item.label}</span>
                  </button>
                ))}
              </div>
            </div>
          ))}
        </nav>

        <div className="border-t my-2 shrink-0" />

        <div className="flex-1 min-h-0 flex flex-col px-3 pb-2">
          <div className="flex items-center justify-between px-2 py-1.5">
            <p className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/70">对话历史</p>
            <Button variant="ghost" size="icon" className="h-6 w-6" title="新对话" onClick={newConversation}>
              <Plus className="w-3.5 h-3.5" />
            </Button>
          </div>
          <div className="flex-1 overflow-auto space-y-0.5">
            {conversations.map((c) => (
              <button
                key={c.id}
                onClick={() => void openConversation(c)}
                className={`w-full flex items-center gap-2 rounded-md px-2.5 py-2 text-xs transition-colors text-left ${activeId === c.id ? "bg-primary/10 text-foreground" : "hover:bg-muted text-muted-foreground"}`}
              >
                <MessageSquare className="w-3.5 h-3.5 shrink-0" />
                <span className="flex-1 truncate">{c.title}</span>
                <span className="text-[10px] text-muted-foreground shrink-0">{new Date(c.updatedAt).toLocaleDateString("zh-CN")}</span>
              </button>
            ))}
            {!conversations.length && (
              <p className="text-xs text-muted-foreground text-center py-4">暂无历史对话<br />在中间对话框开始</p>
            )}
          </div>
          <div className="mt-2 pt-2 border-t flex items-center gap-2 px-1 shrink-0">
            <div className="w-8 h-8 rounded-full bg-primary/10 text-primary flex items-center justify-center text-xs font-bold shrink-0">
              {user.name.slice(0, 2).toUpperCase()}
            </div>
            <div className="min-w-0 flex-1">
              <p className="text-xs font-medium truncate">{user.name}</p>
              <p className="text-[10px] text-muted-foreground truncate">{agent?.name ?? "智能体"}</p>
            </div>
          </div>
        </div>
      </aside>

      {/* 中栏：Agent 对话框 */}
      <section className="w-[420px] shrink-0 border-r bg-card flex flex-col">
        <div className="h-16 px-4 flex items-center gap-2 border-b shrink-0">
          <div className="w-8 h-8 rounded-full bg-primary/10 text-primary flex items-center justify-center shrink-0">
            <MessageSquare className="w-4 h-4" />
          </div>
          <div className="min-w-0 flex-1">
            <p className="text-sm font-semibold truncate">{agent?.name ?? "智能体"}</p>
            <p className="text-[10px] text-muted-foreground">以你的权限工作 · 产出直接落在右侧工作区</p>
          </div>
        </div>
        <ChatPanel
          session={session}
          className="flex-1 min-h-0"
          onActionResult={(result) => {
            // 实时确认渲染闭环：原型动作 → 右栏切预览 + 文件树刷新（每回合即时）。
            if (result.kind === "prototype" && typeof result.previewPath === "string") {
              setPreviewPath(result.previewPath);
              setTab("preview");
              setRefreshKey((k) => k + 1);
            }
          }}
        />
      </section>

      {/* 右栏：Studio 工作台 */}
      <section className="flex-1 min-w-0 flex flex-col">
        <div className="h-16 px-4 flex items-center gap-3 border-b shrink-0">
          <Monitor className="w-4 h-4 text-muted-foreground" />
          <p className="text-sm font-semibold">Studio 工作台</p>
          <div className="flex-1" />
          <div className="flex items-center rounded-lg border p-0.5 text-xs">
            <button
              onClick={() => setTab("editor")}
              className={`flex items-center gap-1 rounded-md px-2.5 py-1 transition-colors ${tab === "editor" ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}
            >
              <FileCode2 className="w-3.5 h-3.5" /> 编辑
            </button>
            <button
              onClick={() => setTab("preview")}
              className={`flex items-center gap-1 rounded-md px-2.5 py-1 transition-colors ${tab === "preview" ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}
            >
              <Eye className="w-3.5 h-3.5" /> 预览
            </button>
          </div>
        </div>
        <div className="flex-1 min-h-0 flex">
          <div className="w-[260px] shrink-0 border-r">
            <FileTree
              tid={tid ?? ""}
              activePath={activePath}
              onOpenFile={(p) => {
                setActivePath(p);
                if (p.toLowerCase().endsWith(".html")) {
                  setPreviewPath(p);
                  setTab("preview");
                } else {
                  setTab("editor");
                }
              }}
              refreshKey={refreshKey}
              onPublish={openPublish}
            />
          </div>
          {tab === "editor" ? (
            <Editor tid={tid ?? ""} path={activePath} onClose={() => setActivePath(null)} />
          ) : (
            <Preview tid={tid ?? ""} path={previewPath} refreshKey={refreshKey} />
          )}
        </div>
      </section>

    </div>

    {/* 上传到远程：发布确认弹层（这一步才算「确认」——本地迭代免确认，归档需显式动作） */}
    {publish && (
      <Modal title="上传工作成果到远程" onClose={() => (publishing ? undefined : setPublish(null))}>
        <div className="space-y-3 text-sm">
          <p className="text-muted-foreground">
            将{publish.isDir ? "打包目录" : "上传文件"}「{publish.path}」到远程「制品管理」，供团队协作与流水线使用。
          </p>
          <label className="block space-y-1">
            <span className="text-xs text-muted-foreground">制品名称</span>
            <input
              value={publish.name}
              onChange={(e) => setPublish({ ...publish, name: e.target.value })}
              className="w-full rounded-lg border bg-background px-3 py-2 text-sm outline-none focus:ring-1 focus:ring-ring"
            />
          </label>
          {publishError && <p className="text-xs text-destructive">{publishError}</p>}
          <div className="flex justify-end gap-2">
            <Button variant="outline" size="sm" disabled={publishing} onClick={() => setPublish(null)}>取消</Button>
            <Button size="sm" disabled={publishing || !publish.name.trim()} onClick={() => void doPublish()}>
              {publishing ? <Loader2 className="w-3.5 h-3.5 mr-1 animate-spin" /> : <Upload className="w-3.5 h-3.5 mr-1" />}
              确认上传
            </Button>
          </div>
        </div>
      </Modal>
    )}

    {toast && (
      <div className="fixed bottom-6 left-1/2 -translate-x-1/2 z-50 rounded-full bg-foreground text-background px-4 py-2 text-xs shadow-lg">
        {toast}
      </div>
    )}

    {/* 窄屏守卫：本地工作台面向桌面尺寸 */}
    <div className="fixed inset-0 z-40 lg:hidden flex-col items-center justify-center gap-3 bg-background text-foreground p-8 text-center flex">
      <Monitor className="w-10 h-10 text-muted-foreground/50" />
      <p className="font-medium">本地工作台需要桌面尺寸</p>
      <p className="text-sm text-muted-foreground">三栏布局请在 1024px 以上宽度的窗口使用。</p>
      <Button variant="outline" size="sm" onClick={onExit}>返回远程协作平台</Button>
    </div>
    </>
  );
}

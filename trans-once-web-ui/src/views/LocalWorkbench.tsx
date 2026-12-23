// 本地工作台——独立全屏三栏形态：
//   左栏 = 新建动作 + 项目/对话树；中栏 = Agent 对话框；右栏 = Studio 工作台。
// 「本地」= 平台服务器本机工作区；远程 DevOps 外壳不在此渲染，
// 通过 onNavigate / onExit 跳回远程视图。
import { useEffect, useMemo, useState } from "react";
import { Rocket, ArrowLeft, Plus, MessageSquare, Monitor, FileCode2, Eye, Upload, Loader2, FolderKanban, ChevronRight, ChevronDown, FolderOpen, ChevronUp, Home, FolderPlus, Trash2, Files, GitBranch, PanelLeftClose, PanelLeftOpen, SquareTerminal, Server } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Modal } from "../components/TeamSelect";
import { ChatPanel } from "../components/chat/ChatPanel";
import { FileTree } from "../components/workbench/FileTree";
import { GitPanel } from "../components/workbench/GitPanel";
import { DiffView, type DiffTarget } from "../components/workbench/DiffView";
import { Editor } from "../components/workbench/Editor";
import { Preview } from "../components/workbench/Preview";
import { MobilePreview } from "../components/workbench/MobilePreview";
import { FormSwitcher, type StudioForm } from "../components/workbench/FormSwitcher";
import { TerminalPanel } from "../components/workbench/TerminalPanel";
import { SshPanel, SshHostListPanel } from "../components/workbench/SshPanel";
import { api } from "../services/api";
import { type ViewId } from "../lib/nav";
import { useSession } from "../lib/session";
import { refreshWorkspace } from "../lib/store";
import { useChatSession } from "../lib/useChatSession";
import type { Conversation, Project, WorkbenchEntry } from "../types";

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
  const { conversations, activeId, agent, newConversation, openConversation, refreshConversations, removeConversation, workdir, setWorkdir } = session;
  const [tab, setTab] = useState<"editor" | "preview" | "diff" | "terminal" | "ssh">("preview");
  // Studio 工作台形态（Web / Android / iOS）：按项目识别自动切 + 手动覆盖
  // （FormSwitcher 持久化）。只影响预览面板，编辑器/终端/git 不动。
  const [form, setForm] = useState<StudioForm>("web");
  // 移动预览激活信号（聊天「启动并预览」→ mobilepreview 动作 → +1）。
  const [mobileActivateKey, setMobileActivateKey] = useState(0);
  // diff 页签目标：单提交文件 diff 或 两提交间比较（Git 面板触发）。
  const [diffTarget, setDiffTarget] = useState<DiffTarget | null>(null);
  // 文件树「历史」按钮 → GitPanel 打开文件提交历史（一次性请求）。
  const [fileHistoryRequest, setFileHistoryRequest] = useState<string | null>(null);
  // 右栏侧边面板：files = 文件管理器；git = 源代码管理；ssh = 远程主机
  // （环境配置来源，点击即登录）——仿 VSCode 活动栏三面板。
  const [sidePanel, setSidePanel] = useState<"files" | "git" | "ssh">("files");
  const [activePath, setActivePath] = useState<string | null>(null);
  const [previewPath, setPreviewPath] = useState<string | null>(null);
  // 聊天「启动并预览」激活运行模式的信号量（每次 +1 触发 Preview 拉取状态）。
  const [devActivateKey, setDevActivateKey] = useState(0);
  const [refreshKey, setRefreshKey] = useState(0);
  // 编辑器强制重载信号：Agent 覆盖写入了「当前已打开的文件」时 +1，让 Editor 重拉磁盘内容。
  const [editorReloadKey, setEditorReloadKey] = useState(0);
  const [publish, setPublish] = useState<{ path: string; isDir: boolean; name: string } | null>(null);
  const [publishing, setPublishing] = useState(false);
  const [publishError, setPublishError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  // 左栏折叠：收起 264px 侧栏为 48px 图标条，宽度让给右侧工作台。
  // 右栏折叠：整个 Studio 工作台收成窄条，此时中栏对话区才变宽占满。
  // 两态独立持久化（localStorage），重开 APP 记住偏好。
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => localStorage.getItem("transonce.localworkbench.sidebar") === "collapsed");
  const [studioCollapsed, setStudioCollapsed] = useState(() => localStorage.getItem("transonce.localworkbench.studio") === "collapsed");
  const collapseSidebar = () => {
    setSidebarCollapsed(true);
    localStorage.setItem("transonce.localworkbench.sidebar", "collapsed");
  };
  const expandSidebar = () => {
    setSidebarCollapsed(false);
    localStorage.setItem("transonce.localworkbench.sidebar", "expanded");
  };
  const collapseStudio = () => {
    setStudioCollapsed(true);
    localStorage.setItem("transonce.localworkbench.studio", "collapsed");
  };
  const expandStudio = () => {
    setStudioCollapsed(false);
    localStorage.setItem("transonce.localworkbench.studio", "expanded");
  };
  // 中栏折叠：收起 Agent 对话区为窄图标条，宽度让给右侧 Studio 工作台。
  const [chatCollapsed, setChatCollapsed] = useState(() => localStorage.getItem("transonce.localworkbench.chat") === "collapsed");
  const collapseChat = () => {
    setChatCollapsed(true);
    localStorage.setItem("transonce.localworkbench.chat", "collapsed");
  };
  const expandChat = () => {
    setChatCollapsed(false);
    localStorage.setItem("transonce.localworkbench.chat", "expanded");
  };
  // 文件/Git 面板折叠：收起 Studio 内的 260px 侧栏为窄图标条，宽度让给编辑/预览区。
  const [filesPanelCollapsed, setFilesPanelCollapsed] = useState(() => localStorage.getItem("transonce.localworkbench.filesPanel") === "collapsed");
  const collapseFilesPanel = () => {
    setFilesPanelCollapsed(true);
    localStorage.setItem("transonce.localworkbench.filesPanel", "collapsed");
  };
  const expandFilesPanel = () => {
    setFilesPanelCollapsed(false);
    localStorage.setItem("transonce.localworkbench.filesPanel", "expanded");
  };
  // 工作目录选择器：current 为正在浏览/选定的目录（相对工作区根）。
  const [dirPicker, setDirPicker] = useState<{ open: boolean; current: string }>({ open: false, current: "" });

  // --- 左栏「项目 → 对话」树 ---------------------------------------------
  const [projects, setProjects] = useState<Project[]>([]);
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [projectForm, setProjectForm] = useState<{ open: boolean; name: string; description: string; error: string | null; busy: boolean }>(
    { open: false, name: "", description: "", error: null, busy: false },
  );

  useEffect(() => {
    if (!tid) return;
    api.projects.list(tid).then(setProjects).catch(() => {});
  }, [tid]);

  // 会话按项目分组：项目块（按创建时间倒序）+ 未分组对话垫底。
  const grouped = useMemo(() => {
    const byProject = new Map<string, Conversation[]>();
    const loose: Conversation[] = [];
    for (const c of conversations) {
      if (c.projectId) {
        const list = byProject.get(c.projectId) ?? [];
        list.push(c);
        byProject.set(c.projectId, list);
      } else {
        loose.push(c);
      }
    }
    const orderedProjects = projects.map((p) => ({ project: p, items: byProject.get(p.id) ?? [] }));
    // 无会话的项目也显示（可从中新建对话）。
    return { orderedProjects, loose };
  }, [conversations, projects]);

  const activeConversation = conversations.find((c) => c.id === activeId) ?? null;
  const activeProject = activeConversation?.projectId ? projects.find((p) => p.id === activeConversation.projectId) ?? null : null;

  const createProject = async () => {
    if (!tid || projectForm.busy) return;
    const name = projectForm.name.trim();
    if (!name) {
      setProjectForm((f) => ({ ...f, error: "请输入项目名称" }));
      return;
    }
    setProjectForm((f) => ({ ...f, busy: true, error: null }));
    try {
      await api.projects.create(tid, { name, description: projectForm.description.trim() || undefined });
      setProjects(await api.projects.list(tid));
      setProjectForm({ open: false, name: "", description: "", error: null, busy: false });
    } catch (e) {
      setProjectForm((f) => ({ ...f, error: e instanceof Error ? e.message : String(e), busy: false }));
    }
  };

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
      // root=对话工作目录（本机绝对路径）：发布本机目录中的文件/目录。
      const artifact = await api.workspace.publish(tid ?? "", publish.path, publish.name || undefined, undefined, workdir || undefined);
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

  return (
    <>
    <div className="fixed inset-0 z-40 hidden lg:flex bg-background text-foreground">
      {/* 左栏：菜单 + 对话历史（可折叠——收起后对话区与工作台占满窗口） */}
      {!sidebarCollapsed && (
      <aside className="w-[264px] bg-card border-r flex flex-col shrink-0">
        <div className="h-16 px-5 flex items-center gap-2.5 border-b shrink-0">
          <div className="w-9 h-9 rounded-xl bg-primary text-primary-foreground flex items-center justify-center shadow-lg shadow-primary/20">
            <Rocket className="w-4.5 h-4.5" />
          </div>
          <div className="min-w-0 flex-1">
            <p className="font-bold tracking-tight leading-tight">本地工作台</p>
            <p className="text-[10px] text-muted-foreground truncate">{tenant.tenant.name} · 本地开发模式</p>
          </div>
          <Button variant="ghost" size="icon" className="h-8 w-8" title="收起菜单栏（对话区与工作台占满窗口）" onClick={collapseSidebar}>
            <PanelLeftClose className="w-4 h-4" />
          </Button>
        </div>

        {/* 顶部动作区：新建对话 / 新建项目 */}
        <div className="px-3 py-3 space-y-1.5 border-b shrink-0">
          <Button
            variant="outline"
            size="sm"
            className="w-full justify-start"
            onClick={() => newConversation(null)}
          >
            <Plus className="w-3.5 h-3.5" /> 新建对话
          </Button>
          <Button
            variant="outline"
            size="sm"
            className="w-full justify-start"
            onClick={() => setProjectForm({ open: true, name: "", description: "", error: null, busy: false })}
          >
            <FolderKanban className="w-3.5 h-3.5" /> 新建项目
          </Button>
        </div>

        {/* 项目 → 对话树 */}
        <div className="flex-1 min-h-0 overflow-auto px-3 py-2 space-y-1">
          {grouped.orderedProjects.map(({ project, items }) => {
            const isCollapsed = collapsed[project.id] ?? false;
            const hasActive = items.some((c) => c.id === activeId);
            return (
              <div key={project.id}>
                <div
                  className={`w-full flex items-center gap-1.5 rounded-md px-2 py-1.5 text-sm transition-colors ${hasActive ? "text-foreground" : "text-muted-foreground hover:text-foreground hover:bg-muted/60"}`}
                >
                  <button
                    onClick={() => setCollapsed((c) => ({ ...c, [project.id]: !isCollapsed }))}
                    title={isCollapsed ? "展开项目对话" : "收起项目对话"}
                    className="flex items-center gap-1.5 flex-1 min-w-0 text-left"
                  >
                    {isCollapsed ? <ChevronRight className="w-3.5 h-3.5 shrink-0" /> : <ChevronDown className="w-3.5 h-3.5 shrink-0" />}
                    <FolderKanban className="w-3.5 h-3.5 shrink-0 text-primary/70" />
                    <span className="truncate text-xs font-medium">{project.name}</span>
                    <span className="text-[10px] text-muted-foreground/70 shrink-0">{items.length}</span>
                  </button>
                  <button
                    title="在该项目下新建对话"
                    onClick={() => { newConversation(project.id); setCollapsed((c) => ({ ...c, [project.id]: false })); }}
                    className="w-5 h-5 rounded flex items-center justify-center text-muted-foreground hover:text-foreground hover:bg-muted shrink-0"
                  >
                    <Plus className="w-3 h-3" />
                  </button>
                </div>
                {!isCollapsed && (
                  <div className="ml-4 mt-0.5 space-y-0.5">
                    {items.map((c) => (
                      <div
                        key={c.id}
                        className={`group flex items-center gap-2 rounded-md px-2.5 py-2 text-xs transition-colors text-left ${activeId === c.id ? "bg-primary/10 text-foreground" : "hover:bg-muted text-muted-foreground"}`}
                      >
                        <button className="flex items-center gap-2 flex-1 min-w-0" onClick={() => void openConversation(c)}>
                          <MessageSquare className="w-3.5 h-3.5 shrink-0" />
                          <span className="flex-1 truncate text-left">{c.title}</span>
                          <span className="text-[10px] text-muted-foreground shrink-0">{new Date(c.updatedAt).toLocaleDateString("zh-CN")}</span>
                        </button>
                        <button
                          className="w-5 h-5 rounded flex items-center justify-center text-muted-foreground/60 hover:text-rose-500 shrink-0 opacity-0 group-hover:opacity-100 transition-opacity"
                          title="删除对话"
                          onClick={() => void removeConversation(c.id)}
                        >
                          <Trash2 className="w-3 h-3" />
                        </button>
                      </div>
                    ))}
                    {!items.length && (
                      <p className="px-2.5 py-2 text-[11px] text-muted-foreground/70">暂无对话，点 + 新建</p>
                    )}
                  </div>
                )}
              </div>
            );
          })}

          {grouped.loose.length > 0 && (
            <div>
              <p className="px-2 py-1.5 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/70">未分组对话</p>
              <div className="space-y-0.5">
                {grouped.loose.map((c) => (
                  <div
                    key={c.id}
                    className={`group flex items-center gap-2 rounded-md px-2.5 py-2 text-xs transition-colors text-left ${activeId === c.id ? "bg-primary/10 text-foreground" : "hover:bg-muted text-muted-foreground"}`}
                  >
                    <button className="flex items-center gap-2 flex-1 min-w-0" onClick={() => void openConversation(c)}>
                      <MessageSquare className="w-3.5 h-3.5 shrink-0" />
                      <span className="flex-1 truncate text-left">{c.title}</span>
                      <span className="text-[10px] text-muted-foreground shrink-0">{new Date(c.updatedAt).toLocaleDateString("zh-CN")}</span>
                    </button>
                    <button
                      className="w-5 h-5 rounded flex items-center justify-center text-muted-foreground/60 hover:text-rose-500 shrink-0 opacity-0 group-hover:opacity-100 transition-opacity"
                      title="删除对话"
                      onClick={() => void removeConversation(c.id)}
                    >
                      <Trash2 className="w-3 h-3" />
                    </button>
                  </div>
                ))}
              </div>
            </div>
          )}

          {!grouped.orderedProjects.length && !grouped.loose.length && (
            <p className="text-xs text-muted-foreground text-center py-6">
              还没有项目与对话<br />点上方「新建项目 / 新建对话」开始
            </p>
          )}
        </div>

        {/* 用户 / Agent 身份 */}
        <div className="border-t px-3 py-2 flex items-center gap-2 shrink-0">
          <div className="w-8 h-8 rounded-full bg-primary/10 text-primary flex items-center justify-center text-xs font-bold shrink-0">
            {user.name.slice(0, 2).toUpperCase()}
          </div>
          <div className="min-w-0 flex-1">
            <p className="text-xs font-medium truncate">{user.name}</p>
            <p className="text-[10px] text-muted-foreground truncate">{agent?.name ?? "智能体"}</p>
          </div>
          <Button variant="ghost" size="icon" className="h-7 w-7" title="返回远程协作平台" onClick={onExit}>
            <ArrowLeft className="w-3.5 h-3.5" />
          </Button>
        </div>
      </aside>
      )}

      {/* 折叠态窄条：仅图标（展开 / 新建对话 / 返回远程） */}
      {sidebarCollapsed && (
        <div className="w-12 bg-card border-r flex flex-col items-center py-3 gap-2 shrink-0">
          <Button variant="ghost" size="icon" className="h-8 w-8" title="展开菜单栏" onClick={expandSidebar}>
            <PanelLeftOpen className="w-4 h-4" />
          </Button>
          <Button variant="ghost" size="icon" className="h-8 w-8" title="新建对话" onClick={() => newConversation(null)}>
            <Plus className="w-4 h-4" />
          </Button>
          <div className="flex-1" />
          <div className="w-8 h-8 rounded-full bg-primary/10 text-primary flex items-center justify-center text-[10px] font-bold shrink-0" title={user.name}>
            {user.name.slice(0, 2).toUpperCase()}
          </div>
          <Button variant="ghost" size="icon" className="h-7 w-7" title="返回远程协作平台" onClick={onExit}>
            <ArrowLeft className="w-3.5 h-3.5" />
          </Button>
        </div>
      )}

      {/* 中栏：Agent 对话框（可向左折叠：折叠时收成窄图标条，宽度让给右侧 Studio 工作台；
          右栏工作台折叠时 flex-1 占满窗口；否则固定 420px） */}
      {chatCollapsed ? (
        <div className="w-12 bg-card border-r flex flex-col items-center py-3 gap-2 shrink-0">
          <Button variant="ghost" size="icon" className="h-8 w-8" title="展开对话区" onClick={expandChat}>
            <PanelLeftOpen className="w-4 h-4" />
          </Button>
          <div className="flex-1 flex flex-col items-center justify-center gap-2 text-muted-foreground">
            <MessageSquare className="w-4 h-4" title="Agent 对话（已折叠）" />
          </div>
        </div>
      ) : (
      <section className={`${studioCollapsed ? "flex-1 min-w-[480px]" : "w-[420px] shrink-0"} border-r bg-card flex flex-col`}>
        <div className="h-16 px-4 flex items-center gap-2 border-b shrink-0">
          <div className="w-8 h-8 rounded-full bg-primary/10 text-primary flex items-center justify-center shrink-0">
            <MessageSquare className="w-4 h-4" />
          </div>
          <div className="min-w-0 flex-1">
            <p className="text-sm font-semibold truncate">
              {agent?.name ?? "智能体"}
              {activeProject && <span className="text-muted-foreground font-normal"> · {activeProject.name}</span>}
            </p>
            <p className="text-[10px] text-muted-foreground truncate">
              {activeProject ? `${activeProject.name} · 项目对话` : "以你的权限工作 · 产出直接落在右侧工作区"}
            </p>
          </div>
          <Button
            variant="ghost"
            size="sm"
            className="h-7 text-[11px] text-muted-foreground"
            title="选择对话的工作目录（右栏工作台与 Agent 产出的根）"
            onClick={() => setDirPicker({ open: true, current: workdir })}
          >
            <FolderOpen className="w-3.5 h-3.5" />
            <span className="max-w-[110px] truncate">{workdir ? workdir : "选目录"}</span>
          </Button>
          <Button variant="ghost" size="icon" className="h-7 w-7" title="折叠对话区（工作台占满窗口）" onClick={collapseChat}>
            <PanelLeftClose className="w-4 h-4" />
          </Button>
        </div>
        {workdir && (
          <div className="px-4 py-1.5 border-b bg-muted/30 flex items-center gap-1.5 shrink-0" title={`工作目录 ${workdir}`}>
            <FolderOpen className="w-3 h-3 text-sky-500 shrink-0" />
            <span className="text-[10px] text-muted-foreground truncate flex-1">{workdir}/</span>
            <button
              className="text-[10px] text-muted-foreground hover:text-foreground shrink-0"
              title="清除工作目录（回到工作区根）"
              onClick={() => void setWorkdir("")}
            >
              ✕
            </button>
          </div>
        )}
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
            // 原型定稿退出：文件树刷新（产物在原位），不切页签。
            if (result.kind === "prototypeExit") {
              setRefreshKey((k) => k + 1);
            }
            // 聊天驱动 dev server（「启动并预览」）：切预览页签并触发
            // Preview 拉取运行状态（starting 轮询 → running 渲染）。
            if (result.kind === "devserver") {
              setTab("preview");
              setDevActivateKey((k) => k + 1);
            }
            // 移动预览（Flutter/Android/iOS 项目的「启动并预览」）：切预览
            // 页签 + 形态自动切到设备平台 + MobilePreview 拉运行状态。
            if (result.kind === "mobilepreview") {
              const platform = typeof result.form === "string" ? (result.form as string) : "";
              if (platform === "ios") setForm("ios");
              else if (platform === "flutter" || platform === "android") setForm("android");
              setTab("preview");
              setMobileActivateKey((k) => k + 1);
            }
            // writefile 动作：Agent 生成的文档真实落盘 → 刷新文件树并打开编辑。
            if (result.kind === "file" && typeof result.path === "string") {
              setRefreshKey((k) => k + 1);
              if (typeof result.previewPath === "string") {
                setPreviewPath(result.previewPath);
                setTab("preview");
              } else {
                // 覆盖写入了当前正打开的文件：path 不变，需强制 Editor 重载磁盘内容。
                if (result.path === activePath) setEditorReloadKey((k) => k + 1);
                setActivePath(result.path);
                setTab("editor");
              }
            }
            // delete 动作：聊天区删除文件/目录真实落盘 → 刷新文件树；
            // 若删的正是当前打开/预览的文件，关闭编辑与预览。
            if (result.kind === "delete" && typeof result.path === "string") {
              setRefreshKey((k) => k + 1);
              if (result.path === activePath) setActivePath(null);
              if (result.path === previewPath) setPreviewPath(null);
            }
            // chat 动作带 changedFiles：Agent 在对话中真实改了工作区文件
            // （前后 git 快照对比）→ 刷新文件树 + Git 面板；若改的正是当前
            // 打开的文件，强制 Editor 重载磁盘内容。
            if (result.kind === "chat" && Array.isArray(result.changedFiles) && result.changedFiles.length > 0) {
              setRefreshKey((k) => k + 1);
              const touched = (result.changedFiles as { path: string }[]).map((f) => f.path);
              if (activePath && touched.includes(activePath)) setEditorReloadKey((k) => k + 1);
            }
          }}
        />
      </section>
      )}

      {/* 右栏：Studio 工作台（可向右折叠：折叠时整栏收成窄图标条，宽度让给中栏） */}
      {studioCollapsed ? (
        <div className="w-12 bg-card border-l flex flex-col items-center py-3 gap-2 shrink-0">
          <Button variant="ghost" size="icon" className="h-8 w-8" title="展开 Studio 工作台" onClick={expandStudio}>
            <PanelLeftOpen className="w-4 h-4 rotate-180" />
          </Button>
          <div className="flex-1 flex flex-col items-center justify-center gap-2 text-muted-foreground">
            <Monitor className="w-4 h-4" title="Studio 工作台（已折叠）" />
          </div>
        </div>
      ) : (
      <section className="flex-1 min-w-0 flex flex-col">
        <div className="h-16 px-4 flex items-center gap-3 border-b shrink-0">
          <Monitor className="w-4 h-4 text-muted-foreground" />
          <p className="text-sm font-semibold">Studio 工作台</p>
          {/* 工作台形态切换（Web/Android/iOS）：按项目识别自动 + 手动覆盖 */}
          <FormSwitcher tid={tid ?? ""} root={workdir || null} form={form} onChange={setForm} />
          <div className="flex-1" />
          <div className="flex items-center rounded-lg border p-0.5 text-xs">
            {/* 页签顺序：预览置首（工作台主场景是「看效果」，编辑其次）。 */}
            <button
              onClick={() => setTab("preview")}
              className={`flex items-center gap-1 rounded-md px-2.5 py-1 transition-colors ${tab === "preview" ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}
            >
              <Eye className="w-3.5 h-3.5" /> 预览
            </button>
            <button
              onClick={() => setTab("editor")}
              className={`flex items-center gap-1 rounded-md px-2.5 py-1 transition-colors ${tab === "editor" ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}
            >
              <FileCode2 className="w-3.5 h-3.5" /> 编辑
            </button>
            {diffTarget && (
              <button
                onClick={() => setTab("diff")}
                title={diffTarget.kind === "commit" ? `差异：${diffTarget.path}` : diffTarget.kind === "worktree" ? `未提交改动：${diffTarget.path}` : `比较：${diffTarget.shaA.slice(0, 8)} ↔ ${diffTarget.shaB.slice(0, 8)}`}
                className={`flex items-center gap-1 rounded-md px-2.5 py-1 transition-colors ${tab === "diff" ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}
              >
                <GitBranch className="w-3.5 h-3.5" /> 差异
              </button>
            )}
            <button
              onClick={() => setTab("terminal")}
              title={`终端（PTY）${workdir ? ` · ${workdir}` : " · 沙箱工作区"}`}
              className={`flex items-center gap-1 rounded-md px-2.5 py-1 transition-colors ${tab === "terminal" ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}
            >
              <SquareTerminal className="w-3.5 h-3.5" /> 终端
            </button>
            <button
              onClick={() => setTab("ssh")}
              title="SSH 远程终端（主机列表在左侧 SSH 面板，点击主机即登录到此处）"
              className={`flex items-center gap-1 rounded-md px-2.5 py-1 transition-colors ${tab === "ssh" ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}
            >
              <Server className="w-3.5 h-3.5" /> SSH
            </button>
          </div>
          <Button variant="ghost" size="icon" className="h-7 w-7" title="折叠工作台（对话区占满窗口）" onClick={collapseStudio}>
            <PanelLeftClose className="w-4 h-4 rotate-180" />
          </Button>
        </div>
        <div className="flex-1 min-h-0 flex">
          {/* 侧边栏（仿 VSCode）：窄活动条切换 文件 / Git / SSH 三个面板（可向左折叠） */}
          {filesPanelCollapsed ? (
            <div className="w-12 shrink-0 border-r flex flex-col items-center py-2 gap-2">
              <Button variant="ghost" size="icon" className="h-8 w-8" title="展开文件面板" onClick={expandFilesPanel}>
                <PanelLeftOpen className="w-4 h-4" />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                className={`h-8 w-8 ${sidePanel === "files" ? "text-foreground" : "text-muted-foreground"}`}
                title="文件管理器"
                onClick={() => { setSidePanel("files"); expandFilesPanel(); }}
              >
                <Files className="w-4 h-4" />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                className={`h-8 w-8 ${sidePanel === "git" ? "text-foreground" : "text-muted-foreground"}`}
                title="源代码管理（暂存 / 提交 / 推送）"
                onClick={() => { setSidePanel("git"); expandFilesPanel(); }}
              >
                <GitBranch className="w-4 h-4" />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                className={`h-8 w-8 ${sidePanel === "ssh" ? "text-foreground" : "text-muted-foreground"}`}
                title="SSH 远程主机（环境配置，点击登录）"
                onClick={() => { setSidePanel("ssh"); expandFilesPanel(); }}
              >
                <Server className="w-4 h-4" />
              </Button>
              <div className="flex-1" />
            </div>
          ) : (
          <div className="w-[260px] shrink-0 border-r flex flex-col">
            <div className="flex border-b shrink-0">
              <button
                onClick={() => setSidePanel("files")}
                title="文件管理器"
                className={`flex-1 flex items-center justify-center gap-1.5 py-1.5 text-[11px] transition-colors ${sidePanel === "files" ? "text-foreground border-b-2 border-primary font-medium" : "text-muted-foreground hover:text-foreground"}`}
              >
                <Files className="w-3.5 h-3.5" /> 文件
              </button>
              <button
                onClick={() => setSidePanel("git")}
                title="源代码管理（暂存 / 提交 / 推送）"
                className={`flex-1 flex items-center justify-center gap-1.5 py-1.5 text-[11px] transition-colors ${sidePanel === "git" ? "text-foreground border-b-2 border-primary font-medium" : "text-muted-foreground hover:text-foreground"}`}
              >
                <GitBranch className="w-3.5 h-3.5" /> Git
              </button>
              <button
                onClick={() => setSidePanel("ssh")}
                title="SSH 远程主机（环境配置，点击登录）"
                className={`flex-1 flex items-center justify-center gap-1.5 py-1.5 text-[11px] transition-colors ${sidePanel === "ssh" ? "text-foreground border-b-2 border-primary font-medium" : "text-muted-foreground hover:text-foreground"}`}
              >
                <Server className="w-3.5 h-3.5" /> SSH
              </button>
              <button
                onClick={collapseFilesPanel}
                title="折叠文件面板（编辑区占满工作台）"
                className="px-2 text-muted-foreground hover:text-foreground flex items-center shrink-0"
              >
                <PanelLeftClose className="w-3.5 h-3.5" />
              </button>
            </div>
            <div className="flex-1 min-h-0">
              {sidePanel === "files" ? (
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
                  onFileHistory={(p) => {
                    // 文件树「历史」→ 切 Git 面板并打开该文件的提交历史。
                    setSidePanel("git");
                    setFileHistoryRequest(p);
                  }}
                  root={workdir}
                />
              ) : sidePanel === "ssh" ? (
                <SshHostListPanel tid={tid ?? ""} onLogin={() => setTab("ssh")} />
              ) : (
                <GitPanel
                  tid={tid ?? ""}
                  root={workdir}
                  refreshKey={refreshKey}
                  fileHistoryRequest={fileHistoryRequest}
                  onFileHistoryConsumed={() => setFileHistoryRequest(null)}
                  onMutated={() => setRefreshKey((k) => k + 1)}
                  onOpenFile={(p) => {
                    setActivePath(p);
                    setTab("editor");
                  }}
                  onShowDiff={(target) => {
                    setDiffTarget(target);
                    setTab("diff");
                  }}
                />
              )}
            </div>
          </div>
          )}
          {/* tab 页签区 keep-alive：条件渲染会卸载视图——预览 iframe（应用
              状态/HMR ws）销毁、终端 xterm 重建、编辑器滚动位丢。改常驻 +
              hidden 切换：DOM 与组件树全保留，切回即原样。 */}
          <Editor hidden={tab !== "editor"} tid={tid ?? ""} path={activePath} onClose={() => setActivePath(null)} root={workdir || undefined} reloadKey={editorReloadKey} />
          <DiffView
            hidden={tab !== "diff"}
            tid={tid ?? ""}
            target={diffTarget}
            root={workdir || undefined}
            onBack={() => setTab("editor")}
          />
          {/* 终端区独立于文件面板存续：visible 由 tab 控制（隐藏时停轮询、
              shell 照活；切回 attach 快照回放）。多会话标签由 TerminalPanel
              内部管理——同一用户可并列多个活 shell，各自独立切/关。 */}
          <TerminalPanel hidden={tab !== "terminal"} tid={tid ?? ""} root={workdir || ""} visible={tab === "terminal"} />
          {/* SSH 远程终端区：与本地终端同构的右侧页签区。左侧 SSH 面板
              （活动栏）只放主机列表，点击主机登录 → 会话渲染在这里；
              visible 由 tab 门闸（隐藏时连接照活、轮询停）。 */}
          <SshPanel tid={tid ?? ""} visible={tab === "ssh"} hidden={tab !== "ssh"} />
          {/* 预览页签区：按 Studio 形态渲染（Web → Preview；Android/iOS →
              MobilePreview），两组件都常驻 keep-alive——hidden 切走不卸载
              （运行中的预览进程、iframe、帧缓存全保留）。 */}
          <Preview hidden={tab !== "preview" || form !== "web"} tid={tid ?? ""} path={previewPath} refreshKey={refreshKey} root={workdir || undefined} devActivateKey={devActivateKey} />
          <MobilePreview hidden={tab !== "preview" || form === "web"} tid={tid ?? ""} root={workdir || null} form={form} activateKey={mobileActivateKey} />
        </div>
      </section>
      )}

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

    {/* 新建项目：本地工作台的项目即远程 projects 表（同一租户，团队共享） */}
    {projectForm.open && (
      <Modal title="新建项目" onClose={() => (projectForm.busy ? undefined : setProjectForm((f) => ({ ...f, open: false })))}>
        <div className="space-y-3 text-sm">
          <p className="text-muted-foreground">项目用于组织本地工作台的对话；与远程「项目管理」共享同一份数据。</p>
          <label className="block space-y-1">
            <span className="text-xs text-muted-foreground">项目名称</span>
            <input
              autoFocus
              value={projectForm.name}
              onChange={(e) => setProjectForm((f) => ({ ...f, name: e.target.value, error: null }))}
              placeholder="如：官网改版"
              className="w-full rounded-lg border bg-background px-3 py-2 text-sm outline-none focus:ring-1 focus:ring-ring"
            />
          </label>
          <label className="block space-y-1">
            <span className="text-xs text-muted-foreground">描述（可选）</span>
            <input
              value={projectForm.description}
              onChange={(e) => setProjectForm((f) => ({ ...f, description: e.target.value }))}
              className="w-full rounded-lg border bg-background px-3 py-2 text-sm outline-none focus:ring-1 focus:ring-ring"
            />
          </label>
          {projectForm.error && <p className="text-xs text-destructive">{projectForm.error}</p>}
          <div className="flex justify-end gap-2">
            <Button variant="outline" size="sm" disabled={projectForm.busy} onClick={() => setProjectForm((f) => ({ ...f, open: false }))}>取消</Button>
            <Button size="sm" disabled={projectForm.busy} onClick={() => void createProject()}>
              {projectForm.busy && <Loader2 className="w-3.5 h-3.5 mr-1 animate-spin" />}
              创建项目
            </Button>
          </div>
        </div>
      </Modal>
    )}

    {/* 工作目录选择：浏览工作区子目录，选定后右栏与 Agent 产出都以它为根 */}
    {dirPicker.open && (
      <DirPickerModal
        tid={tid ?? ""}
        initial={dirPicker.current}
        onClose={() => setDirPicker((d) => ({ ...d, open: false }))}
        onPick={(dir) => {
          void setWorkdir(dir);
          setDirPicker({ open: false, current: dir });
          setActivePath(null);
          setPreviewPath(null);
        }}
      />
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

/** 工作目录选择弹窗：浏览本机目录（默认根=用户主目录，白名单内），
    逐级进入/回退、新建子目录，选定即返回绝对路径。 */
function DirPickerModal({
  tid,
  initial,
  onClose,
  onPick,
}: {
  tid: string;
  initial: string;
  onClose: () => void;
  onPick: (dir: string) => void;
}) {
  // current = 相对浏览根的路径；browse 模式下根 = 白名单第一项（默认家目录）。
  const [current, setCurrent] = useState("");
  const [abs, setAbs] = useState("");
  const [dirs, setDirs] = useState<WorkbenchEntry[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [newName, setNewName] = useState("");
  const [creating, setCreating] = useState(false);

  const load = (rel: string) => {
    setLoading(true);
    setError(null);
    api.workspace.tree(tid, rel, "browse")
      .then((r) => {
        setDirs(r.entries.filter((e) => e.type === "dir" && e.name !== ".git"));
        if (typeof r.absPath === "string") setAbs(r.absPath);
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    if (tid) load("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tid]);

  const join = (dir: string, name: string) => (dir ? `${dir}/${name}` : name);
  const parentOf = (dir: string) => (dir.includes("/") ? dir.slice(0, dir.lastIndexOf("/")) : "");
  // 当前绝对路径 = 后端返回的根 + 相对段。
  const absolute = abs ? (current ? `${abs}/${current}` : abs) : "";

  const enter = (name: string) => {
    const next = join(current, name);
    setCurrent(next);
    load(next);
  };

  const goUp = () => {
    if (!current) return;
    const up = parentOf(current);
    setCurrent(up);
    load(up);
  };

  // 新建子目录：浏览模式下在当前目录创建（createEntry 以 browse 根锚定）。
  const createDir = async () => {
    const name = newName.trim();
    if (!tid || !name || creating) return;
    setCreating(true);
    setError(null);
    try {
      await api.workspace.createEntry(tid, current, name, "dir", "browse");
      setNewName("");
      enter(name);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setCreating(false);
    }
  };

  return (
    <Modal title="选择本机工作目录" onClose={onClose}>
      <div className="space-y-3 text-sm">
        <p className="text-muted-foreground">
          浏览本机目录并选定（默认从用户主目录开始）；右侧工作台与 Agent 产出将以该目录为根。
        </p>
        <div className="flex items-center gap-1.5 rounded-lg border bg-background px-2.5 py-1.5">
          <Home className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
          <span className="text-xs font-medium truncate flex-1" title={absolute}>
            {absolute || "加载中…"}
          </span>
          <button
            className="text-muted-foreground hover:text-foreground shrink-0"
            title="上一级"
            onClick={goUp}
          >
            <ChevronUp className="w-3.5 h-3.5" />
          </button>
        </div>
        <div className="max-h-[240px] overflow-auto rounded-lg border divide-y">
          {loading && <p className="px-3 py-4 text-xs text-muted-foreground text-center">加载中…</p>}
          {error && <p className="px-3 py-2 text-xs text-destructive">{error}</p>}
          {!loading && !error && !dirs.length && (
            <p className="px-3 py-4 text-xs text-muted-foreground text-center">当前目录下没有子目录</p>
          )}
          {dirs.map((d) => (
            <button
              key={d.name}
              className="w-full flex items-center gap-2 px-3 py-2 text-xs hover:bg-muted transition-colors text-left"
              onClick={() => enter(d.name)}
            >
              <FolderOpen className="w-3.5 h-3.5 text-sky-500 shrink-0" />
              <span className="flex-1 truncate">{d.name}</span>
              <ChevronRight className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
            </button>
          ))}
        </div>
        <div className="flex items-center gap-2">
          <input
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); void createDir(); } }}
            placeholder="在当前目录下新建子目录…"
            className="flex-1 min-w-0 rounded-lg border bg-background px-3 py-2 text-sm outline-none focus:ring-1 focus:ring-ring"
          />
          <Button variant="outline" size="sm" disabled={!newName.trim() || creating} onClick={() => void createDir()}>
            {creating ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <FolderPlus className="w-3.5 h-3.5" />}
            新建
          </Button>
        </div>
        <div className="flex justify-end gap-2">
          <Button variant="outline" size="sm" onClick={onClose}>取消</Button>
          <Button size="sm" disabled={!absolute} onClick={() => onPick(absolute)}>选定此目录</Button>
        </div>
      </div>
    </Modal>
  );
}

// 研发工作台插件——原 LocalWorkbench 右栏 Studio 区整体迁入（零行为变化）。
// 自包含：页签条（预览/编辑/差异/终端/SSH）、侧面板活动条（文件/Git/SSH）、
// 6 个 keep-alive 页签区、形态切换器（Web/Android/iOS）。
// 聊天动作经 handleChatAction 消费（chatActions.ts）；文件树刷新信号
// refreshKey 由宿主广播；发布/目录选择经 ctx.emit 触发宿主弹层。
import { useEffect, useMemo, useState } from "react";
import {
  Eye, FileCode2, GitBranch, PanelLeftClose, PanelLeftOpen, Server, SquareTerminal, Files,
} from "lucide-react";
import { FileTree } from "../../FileTree";
import { GitPanel } from "../../GitPanel";
import { DiffView, type DiffTarget } from "../../DiffView";
import { Editor } from "../../Editor";
import { Preview } from "../../Preview";
import { MobilePreview } from "../../MobilePreview";
import { FormSwitcher, type StudioForm } from "../../FormSwitcher";
import { TerminalPanel } from "../../TerminalPanel";
import { SshPanel, SshHostListPanel } from "../../SshPanel";
import { ActivityBarButton, TabButton } from "../../host/kit";
import type { WorkbenchContext, WorkbenchPlugin } from "../../host/types";
import { handleDevChatAction, type DevActionTarget } from "./chatActions";

const TAB_STORAGE_KEY = "transonce.localworkbench.dev.tab";

function DevWorkbenchComponent({ ctx }: { ctx: WorkbenchContext }) {
  const { tid, workdir, refreshKey, emit } = ctx;
  const [tab, setTab] = useState<"editor" | "preview" | "diff" | "terminal" | "ssh">(() => {
    const saved = localStorage.getItem(TAB_STORAGE_KEY);
    return saved === "editor" || saved === "preview" || saved === "diff" || saved === "terminal" || saved === "ssh"
      ? saved : "preview";
  });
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
  // 编辑器强制重载信号：Agent 覆盖写入了「当前已打开的文件」时 +1，让 Editor 重拉磁盘内容。
  const [editorReloadKey, setEditorReloadKey] = useState(0);
  // 文件/Git 面板折叠：收起 260px 侧栏为窄图标条，宽度让给编辑/预览区。
  const [filesPanelCollapsed, setFilesPanelCollapsed] = useState(
    () => localStorage.getItem("transonce.localworkbench.filesPanel") === "collapsed",
  );
  const collapseFilesPanel = () => {
    setFilesPanelCollapsed(true);
    localStorage.setItem("transonce.localworkbench.filesPanel", "collapsed");
  };
  const expandFilesPanel = () => {
    setFilesPanelCollapsed(false);
    localStorage.setItem("transonce.localworkbench.filesPanel", "expanded");
  };

  // 页签选择持久化（重开 APP 记住上次页签）。
  useEffect(() => {
    localStorage.setItem(TAB_STORAGE_KEY, tab);
  }, [tab]);

  // 工作目录切换后清空打开/预览状态（原宿主 DirPicker onPick 行为平移）。
  useEffect(() => {
    setActivePath(null);
    setPreviewPath(null);
  }, [workdir]);

  // 聊天动作消费接口（chatActions.ts 用）：getter 读最新值，避免闭包过期。
  const actionTarget = useMemo<DevActionTarget>(
    () => ({
      setTab,
      setForm,
      setPreviewPath,
      setActivePath,
      setDevActivateKey,
      setMobileActivateKey,
      setEditorReloadKey,
      getActivePath: () => activePath,
      getPreviewPath: () => previewPath,
    }),
    // setState 引用稳定；activePath/previewPath 经 getter 读取。
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  // 把实例接口注册进模块级桥（handleChatAction 是静态契约方法，经桥访问
  // 组件 state；卸载时清空防止悬空引用）。
  useEffect(() => {
    devActionBridge.target = actionTarget;
    return () => { devActionBridge.target = null; };
  }, [actionTarget]);

  return (
    <div className="flex-1 min-h-0 flex flex-col">
      <div className="h-9 px-3 flex items-center gap-2 border-b shrink-0">
        {/* 工作台形态切换（Web/Android/iOS）：按项目识别自动 + 手动覆盖 */}
        <FormSwitcher tid={tid} root={workdir} form={form} onChange={setForm} />
        <div className="flex-1" />
        <div className="flex items-center rounded-lg border p-0.5 text-xs">
          {/* 页签顺序：预览置首（工作台主场景是「看效果」，编辑其次）。 */}
          <TabButton active={tab === "preview"} onClick={() => setTab("preview")} icon={<Eye className="w-3.5 h-3.5" />} label="预览" />
          <TabButton active={tab === "editor"} onClick={() => setTab("editor")} icon={<FileCode2 className="w-3.5 h-3.5" />} label="编辑" />
          {diffTarget && (
            <TabButton
              active={tab === "diff"}
              onClick={() => setTab("diff")}
              title={diffTarget.kind === "commit" ? `差异：${diffTarget.path}` : diffTarget.kind === "worktree" ? `未提交改动：${diffTarget.path}` : `比较：${diffTarget.shaA.slice(0, 8)} ↔ ${diffTarget.shaB.slice(0, 8)}`}
              icon={<GitBranch className="w-3.5 h-3.5" />}
              label="差异"
            />
          )}
          <TabButton
            active={tab === "terminal"}
            onClick={() => setTab("terminal")}
            title={`终端（PTY）${workdir ? ` · ${workdir}` : " · 沙箱工作区"}`}
            icon={<SquareTerminal className="w-3.5 h-3.5" />}
            label="终端"
          />
          <TabButton
            active={tab === "ssh"}
            onClick={() => setTab("ssh")}
            title="SSH 远程终端（主机列表在左侧 SSH 面板，点击主机即登录到此处）"
            icon={<Server className="w-3.5 h-3.5" />}
            label="SSH"
          />
        </div>
      </div>
      <div className="flex-1 min-h-0 flex">
        {/* 侧边栏（仿 VSCode）：窄活动条切换 文件 / Git / SSH 三个面板（可向左折叠） */}
        {filesPanelCollapsed ? (
          <div className="w-12 shrink-0 border-r flex flex-col items-center py-2 gap-2">
            <ActivityBarButton onClick={expandFilesPanel} title="展开文件面板" icon={<PanelLeftOpen className="w-4 h-4" />} />
            <ActivityBarButton active={sidePanel === "files"} onClick={() => { setSidePanel("files"); expandFilesPanel(); }} title="文件管理器" icon={<Files className="w-4 h-4" />} />
            <ActivityBarButton active={sidePanel === "git"} onClick={() => { setSidePanel("git"); expandFilesPanel(); }} title="源代码管理（暂存 / 提交 / 推送）" icon={<GitBranch className="w-4 h-4" />} />
            <ActivityBarButton active={sidePanel === "ssh"} onClick={() => { setSidePanel("ssh"); expandFilesPanel(); }} title="SSH 远程主机（环境配置，点击登录）" icon={<Server className="w-4 h-4" />} />
            <div className="flex-1" />
          </div>
        ) : (
        <div className="w-[260px] shrink-0 border-r flex flex-col">
          <div className="h-9 flex border-b shrink-0">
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
                tid={tid}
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
                onPublish={(path, isDir) => emit({ kind: "publish", path, isDir })}
                onFileHistory={(p) => {
                  // 文件树「历史」→ 切 Git 面板并打开该文件的提交历史。
                  setSidePanel("git");
                  setFileHistoryRequest(p);
                }}
                root={workdir}
              />
            ) : sidePanel === "ssh" ? (
              <SshHostListPanel tid={tid} onLogin={() => setTab("ssh")} />
            ) : (
              <GitPanel
                tid={tid}
                root={workdir}
                refreshKey={refreshKey}
                fileHistoryRequest={fileHistoryRequest}
                onFileHistoryConsumed={() => setFileHistoryRequest(null)}
                onMutated={() => emit({ kind: "refresh" })}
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
        <Editor hidden={tab !== "editor"} tid={tid} path={activePath} onClose={() => setActivePath(null)} root={workdir || undefined} reloadKey={editorReloadKey} />
        <DiffView
          hidden={tab !== "diff"}
          tid={tid}
          target={diffTarget}
          root={workdir || undefined}
          onBack={() => setTab("editor")}
        />
        {/* 终端区独立于文件面板存续：visible 由 tab 控制（隐藏时停轮询、
            shell 照活；切回 attach 快照回放）。多会话标签由 TerminalPanel
            内部管理——同一用户可并列多个活 shell，各自独立切/关。 */}
        <TerminalPanel hidden={tab !== "terminal"} tid={tid} root={workdir || ""} visible={tab === "terminal"} />
        {/* SSH 远程终端区：与本地终端同构的右侧页签区。左侧 SSH 面板
            （活动栏）只放主机列表，点击主机登录 → 会话渲染在这里；
            visible 由 tab 门闸（隐藏时连接照活、轮询停）。 */}
        <SshPanel tid={tid} visible={tab === "ssh"} hidden={tab !== "ssh"} />
        {/* 预览页签区：按 Studio 形态渲染（Web → Preview；Android/iOS →
            MobilePreview），两组件都常驻 keep-alive——hidden 切走不卸载
            （运行中的预览进程、iframe、帧缓存全保留）。 */}
        <Preview hidden={tab !== "preview" || form !== "web"} tid={tid} path={previewPath} refreshKey={refreshKey} root={workdir || undefined} devActivateKey={devActivateKey} />
        <MobilePreview hidden={tab !== "preview" || form === "web"} tid={tid} root={workdir || null} form={form} activateKey={mobileActivateKey} />
      </div>
    </div>
  );
}

// handleChatAction 是静态契约方法，需要访问组件实例 state——模块级桥：
// DevWorkbenchComponent 挂载时写入实例接口，卸载时清空。
const devActionBridge: { target: DevActionTarget | null } = { target: null };

export const DevWorkbench: WorkbenchPlugin = {
  id: "dev",
  label: "研发工作台",
  description: "预览、编辑、差异、终端与 SSH——Web/移动项目的研发工作台（内置）。",
  icon: Eye,
  builtin: true,
  component: DevWorkbenchComponent,
  handleChatAction: (action) => {
    // dev 插件消费全部现有 8 种 kind；未识别的 kind 返回 false 交回宿主
    // 广播链（最终走兜底 toast）。桥未挂载（插件未渲染）时不消费。
    return devActionBridge.target ? handleDevChatAction(action, {} as WorkbenchContext, devActionBridge.target) : false;
  },
};

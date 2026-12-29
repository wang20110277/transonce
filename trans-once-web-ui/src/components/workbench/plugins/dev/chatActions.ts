// dev 插件的聊天动作消费——原 LocalWorkbench onActionResult if-else 链
// 整体迁入（行为不变）。宿主广播 actionResult，激活插件先试 handleChatAction，
// 返回 true 即止；dev 接管全部现有 8 种 kind。
import type { ChatAction, WorkbenchContext } from "../../host/types";

/** dev 插件内部可被聊天动作驱动的状态接口（DevWorkbench 实现并传入）。 */
export interface DevActionTarget {
  setTab: (tab: "editor" | "preview" | "diff" | "terminal" | "ssh") => void;
  setForm: (form: "web" | "android" | "ios") => void;
  setPreviewPath: (path: string | null) => void;
  setActivePath: (path: string | null) => void;
  setDevActivateKey: (fn: (k: number) => number) => void;
  setMobileActivateKey: (fn: (k: number) => number) => void;
  setEditorReloadKey: (fn: (k: number) => number) => void;
  getActivePath: () => string | null;
  getPreviewPath: () => string | null;
}

/** 尝试消费一个聊天动作；返回 true = 已处理（宿主停止广播）。 */
export function handleDevChatAction(action: ChatAction, ctx: WorkbenchContext, t: DevActionTarget): boolean {
  const bump = (setter: DevActionTarget["setDevActivateKey"]) => setter((k) => k + 1);

  switch (action.kind) {
    // 原型动作：切预览页签渲染 + 文件树刷新（每回合即时确认闭环）。
    case "prototype": {
      if (typeof action.previewPath === "string") {
        t.setPreviewPath(action.previewPath);
        t.setTab("preview");
        ctx.refreshKey; // refreshKey 由宿主广播，插件只消费
      }
      return true;
    }
    // 原型定稿退出：产物在原位，不切页签（refreshKey 由宿主广播）。
    case "prototypeExit":
      return true;
    // 聊天驱动 dev server（「启动并预览」）：切预览页签并触发 Preview 拉状态。
    case "devserver":
      t.setTab("preview");
      bump(t.setDevActivateKey);
      return true;
    // 移动预览（Flutter/Android/iOS）：切预览页签 + 形态自动切设备平台。
    case "mobilepreview": {
      const platform = typeof action.form === "string" ? action.form : "";
      if (platform === "ios") t.setForm("ios");
      else if (platform === "flutter" || platform === "android") t.setForm("android");
      t.setTab("preview");
      bump(t.setMobileActivateKey);
      return true;
    }
    // writefile：Agent 生成的文档真实落盘 → 打开编辑/预览。
    // （refreshKey 由宿主对 file kind 直接 +1，插件只管视图。）
    case "file": {
      if (typeof action.path !== "string") return true;
      if (typeof action.previewPath === "string") {
        t.setPreviewPath(action.previewPath);
        t.setTab("preview");
      } else {
        // 覆盖写入了当前正打开的文件：path 不变，需强制 Editor 重载磁盘内容。
        if (action.path === t.getActivePath()) bump(t.setEditorReloadKey);
        t.setActivePath(action.path);
        t.setTab("editor");
      }
      return true;
    }
    // delete：删的正是当前打开/预览的文件 → 关编辑与预览。
    case "delete": {
      if (typeof action.path !== "string") return true;
      if (action.path === t.getActivePath()) t.setActivePath(null);
      if (action.path === t.getPreviewPath()) t.setPreviewPath(null);
      return true;
    }
    // chat.changedFiles：Agent 真实改了工作区文件（前后 git 快照对比）；
    // 若改的正是当前打开的文件，强制 Editor 重载磁盘内容。
    case "chat": {
      if (Array.isArray(action.changedFiles) && action.changedFiles.length > 0) {
        const touched = (action.changedFiles as { path: string }[]).map((f) => f.path);
        const activePath = t.getActivePath();
        if (activePath && touched.includes(activePath)) bump(t.setEditorReloadKey);
      }
      return true;
    }
    // gitcommit：Agent 提交/推送完成 → Git 面板刷新（refreshKey 由宿主广播）。
    case "gitcommit":
      return true;
    default:
      return false;
  }
}

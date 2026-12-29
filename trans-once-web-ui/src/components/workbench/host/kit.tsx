// 工作台共享 kit：从现 Studio 抽出的可复用壳件——插件按需组合，
// 宿主不感知具体页签/面板（页签集与面板集是插件自包含的）。
import type { ReactNode } from "react";

/** 页签条按钮（分段控件形态，与现 Studio 头部一致）。 */
export function TabButton({
  active,
  onClick,
  title,
  icon,
  label,
}: {
  active: boolean;
  onClick: () => void;
  title?: string;
  icon: ReactNode;
  label: string;
}) {
  return (
    <button
      onClick={onClick}
      title={title}
      className={`flex items-center gap-1 rounded-md px-2.5 py-1 transition-colors ${active ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}
    >
      {icon} {label}
    </button>
  );
}

/** keep-alive 容器：常驻挂载 + hidden 切换（DOM 与组件树全保留，
    切回即原样——预览 iframe 运行态、终端 xterm 回放、编辑器滚动位）。 */
export function KeepAliveSection({
  hidden,
  children,
  className = "",
}: {
  hidden: boolean;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`${className} ${hidden ? "hidden" : "flex-1 min-w-0 flex flex-col"}`} aria-hidden={hidden}>
      {children}
    </section>
  );
}

/** 侧面板活动条按钮（仿 VSCode 窄图标条）。 */
export function ActivityBarButton({
  active,
  onClick,
  title,
  icon,
}: {
  active?: boolean;
  onClick: () => void;
  title: string;
  icon: ReactNode;
}) {
  return (
    <button
      onClick={onClick}
      title={title}
      className={`h-8 w-8 rounded flex items-center justify-center transition-colors ${active ? "text-foreground" : "text-muted-foreground hover:text-foreground"}`}
    >
      {icon}
    </button>
  );
}

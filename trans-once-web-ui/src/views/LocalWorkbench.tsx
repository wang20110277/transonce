// 本地工作台——三栏全屏形态（占位骨架，Task 9 落地完整布局与 onNavigate）。
// 「本地」= 平台服务器本机工作区；远程 DevOps 外壳不在此渲染。
import { Button } from "@/components/ui/button";

export function LocalWorkbench({ onExit }: { onExit: () => void }) {
  return (
    <div className="fixed inset-0 z-40 flex bg-background">
      <aside className="w-[264px] border-r flex flex-col p-4 gap-3">
        <p className="font-bold">本地工作台</p>
        <Button variant="outline" size="sm" onClick={onExit}>返回平台</Button>
      </aside>
      <section className="w-[420px] border-r p-4 text-sm text-muted-foreground">对话框（待接入）</section>
      <section className="flex-1 p-4 text-sm text-muted-foreground">Studio 工作台（待接入）</section>
    </div>
  );
}

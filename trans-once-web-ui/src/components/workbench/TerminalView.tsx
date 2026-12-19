// 工作台终端——xterm.js 模拟器 + 后端 PTY 会话（帧式长轮询）。
//
// 多终端支持：本组件是「单会话面板」，由 TerminalPanel 容器按 sid 实例化，
// 每个实例持一个后端活 shell；终端 tab 切换靠 hidden 保留 DOM（keep-alive），
// visible 门闸控制轮询启停。会话生命周期（open/list/close）归容器管，
// 本组件只负责把给定 sid 渲染成可交互终端，会话结束时回调 onClose 让
// 容器回收移除。
//
// 模型参考 dsh-better-sidebar 的 TerminalView.tsx（src/client/terminal/）：
// - **进程生命周期归后端**：视图拆卸（切 tab/折叠面板）不杀 shell，
//   显式「新建」才换会话、「关闭」才杀进程——后端持有 PTY，重进终端
//   tab 能接回同一个活 shell（attach 快照整屏回放）。
// - **帧协议**：snapshot（重接首帧，reset+write 整屏回放）/ output 增量 /
//   exit（已退出，回调容器移除本 tab）。output 帧带递增 sequence，重复或
//   乱序帧丢弃（网络重试幂等）。
// - **回压**：长轮询 wait=15s 挂起等新帧；页面隐藏（切 tab/最小化）时
//   停轮询——输出先落后端环形缓冲，回来 attach 快照即可，不丢内容。
// - **fit**：ResizeObserver 驱动 FitAddon，尺寸变化透传后端
//   TIOCSWINSZ，shell 自己重排提示符。
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import "@xterm/xterm/css/xterm.css";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { api } from "../../services/api";
import type { TerminalFrame } from "../../types";

export function TerminalView({ tid, sid, visible, hidden = false, mode = "local", onClose }: {
  /** 列表里的 key。项目未安装 @types/react，自定义组件要在 props 里声明才能通过 tsc（同 common.tsx 的 Pill）。 */
  key?: string;
  tid: string;
  sid: string;
  /** 会话形态：local = 后端 PTY（默认）；ssh = paramiko 远程 shell。
      只影响 API 前缀（terminals/* vs ssh/sessions/*），帧协议与渲染完全一致。 */
  mode?: "local" | "ssh";
  /** 是否当前活跃（轮询门闸 + 聚焦）。 */
  visible: boolean;
  /** keep-alive 隐藏（tab 切走）：xterm DOM 保留，轮询由 visible 门闸。 */
  hidden?: boolean;
  /** 会话已结束（自然退出/后端回收/用户点关闭）：通知容器回收移除。 */
  onClose: () => void;
}) {
  const [phase, setPhase] = useState<"running" | "exited">("running");
  // 帧消费句柄：挂到 ref 让轮询循环读到最新状态而不重建循环。
  const applyFrameRef = useRef<(f: TerminalFrame) => void>(() => {});
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const exited = phase === "exited";
  // API 面：按 mode 选 terminal*/ssh* 两套方法（帧语义同构）。
  const io = mode === "ssh"
    ? {
      frames: api.workspace.sshSessionFrames,
      input: api.workspace.sshSessionInput,
      resize: api.workspace.sshSessionResize,
    }
    : {
      frames: api.workspace.terminalFrames,
      input: api.workspace.terminalInput,
      resize: api.workspace.terminalResize,
    };

  // --- xterm 模拟器（绑定会话 id；换会话 = 换模拟器） ------------------------
  const hostRef = useRef<HTMLDivElement | null>(null);
  const xtermRef = useRef<Terminal | null>(null);
  const fitRef = useRef<FitAddon | null>(null);
  const lastSeqRef = useRef(0);
  // 稳定 ref：tid 可能随切租户变化，轮询/输入/尺寸回调须读到最新值。
  const tidRef = useRef(tid);
  tidRef.current = tid;
  const phaseRef = useRef(phase);
  phaseRef.current = phase;
  const visibleRef = useRef(visible);
  visibleRef.current = visible;
  // 模拟器代数：每次重建（含卸载后重挂）+1——轮询循环以它为门闸，
  // 新模拟器必须先拿到一帧 snapshot 回放才能开始消费增量帧。
  const [termGeneration, setTermGeneration] = useState(0);
  const termGenerationRef = useRef(0);
  const replayedForRef = useRef(-1);

  useLayoutEffect(() => {
    const node = hostRef.current;
    if (!node) return;
    const xterm = new Terminal({
      // 等宽字体栈：JetBrains Mono 自托管（index.css @fontsource），
      // 未加载/缺失时回落系统等宽——绝不能继承宿主的比例字体
      // （Geist Variable），否则终端列全部错位。
      fontFamily: '"JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
      // 稍大一点更易读（12.5 偏小），行距用等宽字体标准 1.2 倍。
      fontSize: 13,
      letterSpacing: 0,
      lineHeight: 1.2,
      cursorBlink: true,
      scrollback: 4000,
      // 深色底 + 完整 ANSI 调色板（One Dark 风格）：ls/git/clang 输出
      // 的 16 色 + 亮色变体都给到，避免默认色的刺眼蓝/紫。
      theme: {
        background: "#0d0d12",
        foreground: "#c9c9d4",
        cursor: "#e6e6ef",
        cursorAccent: "#0d0d12",
        selectionBackground: "#3d5a89",
        black: "#282833",
        red: "#e06c75",
        green: "#98c379",
        yellow: "#e5c07b",
        blue: "#61afef",
        magenta: "#c678dd",
        cyan: "#56b6c2",
        white: "#c9c9d4",
        brightBlack: "#5b5b6b",
        brightRed: "#ff7b86",
        brightGreen: "#b3e08c",
        brightYellow: "#f2d58a",
        brightBlue: "#84c4ff",
        brightMagenta: "#e29bf0",
        brightCyan: "#7fe0e8",
        brightWhite: "#f0f0f5",
      },
      allowProposedApi: true,
    });
    const fit = new FitAddon();
    xterm.loadAddon(fit);
    xterm.open(node);
    try {
      fit.fit();
    } catch {
      /* 容器未布局好时静默 */
    }
    xtermRef.current = xterm;
    fitRef.current = fit;
    lastSeqRef.current = 0;
    // 新代模拟器：标记未回放，并通知轮询循环重拉快照。
    const generation = termGenerationRef.current + 1;
    termGenerationRef.current = generation;
    setTermGeneration(generation);
    // 键击 → 后端（PTY 写 / SSH channel send）。
    const ioRef = { input: io.input };
    const onData = xterm.onData((data) => {
      if (phaseRef.current === "running") void ioRef.input(tidRef.current, sid, data).catch(() => {});
    });
    // 尺寸自适应 → 透传（TIOCSWINSZ / channel resize_pty）。
    const resizeRef = { resize: io.resize };
    const observer = new ResizeObserver(() => {
      if (!visibleRef.current) return;
      try {
        fit.fit();
        const { cols, rows } = xterm;
        void resizeRef.resize(tidRef.current, sid, cols, rows).catch(() => {});
      } catch {
        /* display:none 时 fit 抛错，忽略 */
      }
    });
    if (node.clientWidth > 0) observer.observe(node);
    return () => {
      observer.disconnect();
      onData.dispose();
      xterm.dispose();
      xtermRef.current = null;
      fitRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sid]);

  // 帧应用器：snapshot 整屏回放 / output 增量 / exit 收尾。
  applyFrameRef.current = (f: TerminalFrame) => {
    // exit 帧不依赖 xterm 是否就绪：会话已死，直接通知容器移除。
    if (f.type === "exit") {
      setPhase("exited");
      onCloseRef.current();
      return;
    }
    const xterm = xtermRef.current;
    if (!xterm) return;
    if (f.type === "snapshot") {
      xterm.reset();
      xterm.write(f.screen);
      lastSeqRef.current = 0;
      // 快照含全部历史语料，本代模拟器已完整回放。
      replayedForRef.current = termGenerationRef.current;
    } else if (f.type === "output") {
      if (f.sequence > lastSeqRef.current) {
        lastSeqRef.current = f.sequence;
        xterm.write(f.data);
      }
    }
  };

  // --- 长轮询循环 -----------------------------------------------------------
  useEffect(() => {
    if (phase !== "running") return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const loop = async (initialAttach: boolean) => {
      let attach = initialAttach;
      while (!stopped) {
        // 新代模拟器尚未回放快照：本轮必须 attach（重挂后 pending 已清，
        // 不回放快照就永远黑屏）。回放完成后恢复纯增量。
        if (replayedForRef.current < termGenerationRef.current) attach = true;
        // 页面隐藏（切 tab/折叠）：停轮询。输出落后端缓冲，回来 attach 快照。
        if (!visibleRef.current) {
          attach = true; // 回来必然是新代模拟器或错过的增量：快照最稳
          timer = setTimeout(() => {
            void loop(attach);
          }, 500);
          return;
        }
        try {
          const res = await io.frames(tidRef.current, sid, {
            wait: attach ? 1 : 15,
            attach,
          });
          if (stopped) return;
          for (const f of res.frames) applyFrameRef.current(f);
          if (res.info && res.info.state === "exited") {
            setPhase("exited");
            return;
          }
          // 快照帧已带回（或会话本就无历史）：本轮回放门闸解除，后续纯增量。
          if (attach && (replayedForRef.current >= termGenerationRef.current || !res.frames.some((f) => f.type === "snapshot"))) {
            attach = false;
          }
        } catch {
          if (stopped) return;
          // 网络抖动：退避半秒重试；重试仍带 attach（未回放前不能丢快照）。
          await new Promise((r) => setTimeout(r, 500));
        }
      }
    };

    // 挂载/重挂载：新代模拟器 → 首轮 attach 拉快照。
    void loop(replayedForRef.current < termGenerationRef.current);
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
    // termGeneration 进依赖：切 tab 回来重建模拟器后重启轮询循环。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sid, phase, termGeneration]);

  // 终端可见时聚焦（切回 tab 即可继续打字）。
  useEffect(() => {
    if (visible && phase === "running") xtermRef.current?.focus();
  }, [visible, phase]);

  return (
    <div hidden={hidden} className="flex-1 min-w-0 flex flex-col bg-[#0d0d12]">
      {/* 模拟器容器：顶部 banner 由 TerminalPanel 的会话 tab 栏承担，这里不重复 */}
      <div className="flex-1 min-h-0 px-1.5 py-1" ref={hostRef} />
      {exited && (
        <div className="px-3 py-2 border-t border-zinc-800/80 text-[11px] text-zinc-400 shrink-0">
          终端进程已结束。
        </div>
      )}
    </div>
  );
}

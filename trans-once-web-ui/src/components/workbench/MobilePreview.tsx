// 移动预览面板（Studio Android/iOS 形态的「预览」页签）。
//   目标一次选择：单个「预览目标」下拉涵盖所有设备 + Web 壳降级项，
//   选完直接点「运行」——模式（镜像/Web 壳）由所选目标推导，不再单独切；
//   视口壳（iPhone/Pixel 外观）跟随 Studio 形态自动走，不再手动选。
//   L1 设备镜像：后端 flutter run -d <id> + adb/simctl 拍帧，前端带认证
//   fetch 拉帧转 blob URL 渲染（长轮询 frame-wait 逐帧刷新），点击镜像即交互；
//   L2 Web 壳：flutter run -d chrome 的端口直连 iframe。
// keep-alive：hidden 切走时停轮询定时器，预览进程与已拉帧保留。
import { useEffect, useMemo, useRef, useState } from "react";
import type { MouseEvent as ReactMouseEvent } from "react";
import { Eye, Globe, Loader2, Play, RefreshCw, Smartphone, Square, Terminal } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "../../services/api";
import type { DeviceList, MobilePreviewStatus } from "../../types";

const PHONE_SHELLS = {
  ios: { w: 390, h: 844, label: "iPhone" },
  android: { w: 412, h: 915, label: "Pixel" },
} as const;

/** deviceId 是否 Android 形态（emulator-* / 数字序列号）。
 *  必须与后端 workspace_mobile.stream_start/tap 的判定严格对齐
 *  （emulator- 前缀，或去连字符后纯数字）。iOS 模拟器 UDID 是 36 位
 *  UUID，首字符为数字的概率约 6 成——旧的 /^(emulator-|\d)/ 会让这类
 *  UDID 误判成 Android：挂上 VideoMirror → stream/start 400 报
 *  「iOS 模拟器请用帧镜像模式」，同时 PNG 帧泵被跳过 → 预览黑屏。 */
const isAndroidDeviceId = (id: string | null | undefined): boolean => {
  if (!id) return false;
  if (id.startsWith("emulator-")) return true;
  // 纯数字 + 连字符（序列号形态）；UUID 含 a-f 字母自然落空
  return /^[0-9-]+$/.test(id) && /\d/.test(id);
};

export function MobilePreview({
  tid,
  root,
  form,
  activateKey = 0,
  hidden = false,
}: {
  tid: string;
  /** 本机工作目录（绝对路径，经后端白名单锚定）。 */
  root: string | null;
  /** Studio 形态（android/ios）——决定视口壳外观与设备默认排序。 */
  form: "web" | "android" | "ios";
  /** 聊天「启动并预览」（mobilepreview 动作）激活信号。 */
  activateKey?: number;
  hidden?: boolean;
}) {
  const [status, setStatus] = useState<MobilePreviewStatus | null>(null);
  const [devices, setDevices] = useState<DeviceList | null>(null);
  // 预览目标："" = 未选；"web" = Web 壳；其余 = 设备 id。
  const [target, setTarget] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [frameUrl, setFrameUrl] = useState<string | null>(null);
  const [showLog, setShowLog] = useState(false);
  // 点击后等 UI 反应的提示（软渲染模拟器 tap 生效但画面更新慢达数秒——
  // 没这个提示用户以为点击没反应）。
  const [tapPending, setTapPending] = useState(false);
  const statusRef = useRef<MobilePreviewStatus | null>(null);
  // 解码器不可用降级回调（useRef 稳定引用——内联箭头函数会每次渲染变，
  // 撞上 VideoMirror 的 effect 依赖导致「重订阅风暴」：POST stream/start +
  // GET stream 每秒循环。空实现：降级由 useVideoStream 条件翻转自然实现）。
  const fatalRef = useRef(() => {}).current;
  const pendingRevokeRef = useRef<string | null>(null);
  const tappingRef = useRef(false);
  statusRef.current = status;

  const platform = form === "ios" ? "ios" : "android";
  const shellSpec = PHONE_SHELLS[platform];

  // 设备下拉条目：只列本形态平台的设备（Android 形态只列 Android 设备，
  // iOS 形态只列 iOS 模拟器）——跨平台设备不混进来，选择即所见；
  // Web 壳作为兜底项固定在末尾（无设备时的降级选项，须显式选）。
  const platformItems = useMemo(() => {
    const items = devices?.items ?? [];
    return items.filter((d) => d.platform === platform);
  }, [devices, platform]);

  // root 变化（切对话/工作目录）时复位运行状态。
  useEffect(() => {
    setStatus(null);
    setError(null);
    setFrameUrl(null);
    setDevices(null);
    setShowLog(false);
    setTapPending(false);
  }, [tid, root]);

  // 设备列表（挂载 + 每 30s 刷新——插拔模拟器可发现）。
  useEffect(() => {
    if (!tid) return;
    let alive = true;
    const load = () => api.workspace.devices(tid).then((d) => {
      if (!alive) return;
      setDevices(d);
      // 默认目标：本形态平台第一台【在线】设备（模拟器优先于真机）；
      // 全离线时退第一台同平台设备（iOS 可按需 boot，Android 拉起会失败
      // 但用户可显式选）；一台同平台设备都没有 → 空（须显式选 Web 壳）。
      setTarget((cur) => {
        const pick = () => {
          const mine = d.items.filter((i) => i.platform === platform);
          const online = mine.filter((i) => i.state !== "Shutdown");
          const pool = online.length ? online : mine;
          const emu = pool.find((i) => i.type === "emulator");
          return (emu ?? pool[0])?.id ?? "";
        };
        if (!cur || cur === "web") return cur || pick();
        // 形态切换清残留：cur 是另一平台的设备，或已不在线（拔掉）→ 重选默认。
        const hit = d.items.find((i) => i.id === cur);
        if (!hit || hit.platform !== platform) return pick();
        return cur;
      });
    }).catch(() => {});
    load();
    const timer = setInterval(load, 30000);
    return () => { alive = false; clearInterval(timer); };
  }, [tid, platform]);

  // 聊天驱动激活：拉一次状态（starting/installing 则进入轮询）。
  useEffect(() => {
    if (!tid || !root || activateKey === 0) return;
    api.workspace.mobileStatus(tid, root).then(setStatus).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activateKey]);

  // starting/installing 期间轮询状态（running 翻转即开始拉帧）。
  useEffect(() => {
    if (hidden || !tid || !root) return;
    if (!status || (status.status !== "starting" && status.status !== "installing")) return;
    const timer = setInterval(() => {
      api.workspace.mobileStatus(tid, root).then(setStatus).catch(() => {});
    }, status.status === "installing" ? 3000 : 2000);
    return () => clearInterval(timer);
  }, [tid, root, status?.status, hidden]);

  // running 健康巡检（进程被 kill → 翻 stopped）+ 镜像帧拉取。
  useEffect(() => {
    if (hidden || !tid || !root) return;
    if (!status || status.status !== "running") return;
    if (status.mode === "web") {
      // Web 壳：iframe 直连端口，只做低频健康巡检。
      const timer = setInterval(() => {
        api.workspace.mobileStatus(tid, root).then((s) => {
          if (statusRef.current?.status === "running" && s.status !== "running") setStatus(s);
        }).catch(() => {});
      }, 8000);
      return () => clearInterval(timer);
    }
    // 视频流镜像启用时跳过 PNG 帧泵（Android + WebCodecs 可用）：两套镜像
    // 并行纯属浪费，且帧到达触发渲染又加剧 SSE 重挂。
    const isAndroidMirror = status.mode === "mirror"
      && isAndroidDeviceId(status.deviceId) && "VideoDecoder" in window;
    if (isAndroidMirror) return;
    // 镜像模式：长轮询等帧 → 拉帧渲染（帧泵在后端，前端只是消费者）。
    let alive = true;
    let objectUrl: string | null = null;
    const pump = async () => {
      while (alive) {
        try {
          const r = await api.workspace.mobileFrameWait(tid, root, 8);
          if (!alive) return;
          if (r.stopped) {
            setStatus((s) => (s ? { ...s, status: "stopped" } : s));
            return;
          }
          if (r.timeout) continue;
          const url = await api.workspace.mobileFrame(tid, root);
          if (!alive) { if (url) URL.revokeObjectURL(url); return; }
          if (url) {
            // 旧帧延迟回收：换 src 时浏览器在新帧解码完成前仍显示旧图，
            // 立刻 revoke 旧 blob 会出现黑屏闪烁——等新帧 onLoad 再回收。
            if (objectUrl) pendingRevokeRef.current = objectUrl;
            objectUrl = url;
            setFrameUrl(url);
          }
        } catch {
          if (!alive) return;
          await new Promise((res) => setTimeout(res, 2000));
        }
      }
    };
    void pump();
    return () => {
      alive = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      const pending = pendingRevokeRef.current;
      if (pending) URL.revokeObjectURL(pending);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tid, root, status?.status, status?.mode, hidden]);

  const start = () => {
    if (!tid || !root || busy) return;
    setBusy(true);
    setError(null);
    // 目标一次选择：web → Web 壳模式；设备 id → 镜像模式（后端重启换目标的预览）。
    const mode = target === "web" ? "web" : "mirror";
    api.workspace.mobileStart(tid, root, mode, target === "web" ? undefined : target || undefined)
      .then(setStatus)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setBusy(false));
  };

  const stop = () => {
    if (!tid || !root || busy) return;
    setBusy(true);
    setError(null);
    // 视频流会话与移动预览进程同停（screenrecord 循环进程回收）。
    api.workspace.mobileStreamStop(tid, root).catch(() => {});
    api.workspace.mobileStop(tid, root)
      .then((s) => { setStatus(s); setFrameUrl(null); })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setBusy(false));
  };

  const running = status?.status === "running";
  const pending = status?.status === "starting" || status?.status === "installing";
  const webUrl = running && status?.mode === "web" && status.port != null ? `http://127.0.0.1:${status.port}/` : null;
  const activeDevice = useMemo(
    () => devices?.items.find((d) => d.id === (status?.deviceId ?? "")) ?? null,
    [devices, status?.deviceId],
  );
  // 视频流镜像（Android L1+）：H264 流 + WebCodecs 解码，点击后 1.6–4s 出画面
  // （PNG 帧泵是 8–10s）。仅 Chromium 系（VideoDecoder 可用）且 Android 设备。
  const isAndroidDevice = isAndroidDeviceId(status?.deviceId);
  const videoMirrorCapable = typeof window !== "undefined" && "VideoDecoder" in window;
  const useVideoStream = running && status?.mode === "mirror" && isAndroidDevice && videoMirrorCapable;

  return (
    <div hidden={hidden} className="flex-1 min-w-0 flex flex-col">
      {/* 工具行：状态 + 预览目标（一次选择）+ 运行/停止 */}
      <div className="px-3 py-2 border-b flex items-center gap-2 shrink-0 flex-wrap">
        {running ? <Play className="w-3.5 h-3.5 text-emerald-500 shrink-0" /> : pending ? <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" /> : <Smartphone className="w-3.5 h-3.5 text-muted-foreground shrink-0" />}
        <p className="text-xs font-medium truncate flex-1 min-w-[80px]" title={root ?? ""}>
          {running
            ? status?.mode === "web" ? "Flutter Web 预览" : `设备镜像 · ${activeDevice?.name ?? status?.deviceId ?? ""}`
            : pending ? "移动预览启动中…" : "移动预览"}
          {running && <span className="text-muted-foreground font-normal">（{status?.mode === "web" ? "Web 壳" : "镜像"}）</span>}
        </p>
        {/* 预览目标：本形态设备 + Web 壳（运行中只展示、不可切——先停止）。
            下拉按形态分组：只列本平台设备并已赋默认值，Web 壳在末尾须显式选。 */}
        {!running && !pending && (
          <div className="flex items-center gap-1.5 shrink-0">
            <select
              value={target}
              onChange={(e) => setTarget(e.target.value)}
              className="h-6 max-w-[220px] rounded-md border bg-background px-1.5 text-[11px] outline-none shrink-0"
              title="预览目标：本平台设备或 Web 壳"
            >
              <option value="">{platformItems.length ? "选择设备…" : "本平台暂无设备"}</option>
              {platformItems.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name}（{d.type === "emulator" ? "模拟器" : "真机"}{d.state === "Shutdown" ? " · 未启动" : ""}）
                </option>
              ))}
              <option value="web">Web 壳（浏览器预览）</option>
            </select>
          </div>
        )}
        {running && status?.mode === "mirror" && (
          <p className="text-[11px] text-muted-foreground truncate max-w-[200px] shrink-0" title="当前预览目标">
            {activeDevice?.name ?? status?.deviceId ?? ""}
          </p>
        )}
        {running ? (
          <Button
            variant="ghost" size="sm" className="h-6 px-2 text-[11px] text-rose-500 hover:text-rose-600 shrink-0"
            disabled={busy}
            title="停止移动预览（flutter run 进程）"
            onClick={stop}
          >
            {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Square className="w-3 h-3" />}
            停止
          </Button>
        ) : (
          <Button
            variant="ghost" size="sm" className="h-6 px-2 text-[11px] shrink-0"
            disabled={!tid || !root || busy || pending || !target}
            title={root ? "在所选目标上运行移动预览" : "先在左上角选择本机工作目录"}
            onClick={start}
          >
            {busy || pending ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Play className="w-3.5 h-3.5" />}
            {pending ? (status?.status === "installing" ? "装依赖中…" : "启动中…") : "运行"}
          </Button>
        )}
        {running && (
          <Button variant="ghost" size="icon" className="h-6 w-6 shrink-0" title="启动日志" onClick={() => setShowLog((v) => !v)}>
            <Terminal className="w-3.5 h-3.5" />
          </Button>
        )}
      </div>

      {/* 工具链引导（flutter/adb 均缺席时） */}
      {devices && !devices.toolchains.flutter && (
        <div className="mx-2 my-1 text-[10px] text-amber-600 dark:text-amber-400 bg-amber-500/10 rounded px-2 py-1">
          宿主机未安装 flutter 命令——镜像预览需要 Flutter SDK；已装时可选「Web 壳」用浏览器预览。
        </div>
      )}

      {error && <div className="mx-2 my-1 text-[10px] text-destructive bg-destructive/10 rounded px-2 py-1 whitespace-pre-wrap">{error}</div>}

      {status?.status === "installing" && (
        <div className="mx-2 my-1 text-[10px] text-muted-foreground bg-muted/50 rounded px-2 py-1 flex items-center gap-1.5">
          <Loader2 className="w-3 h-3 animate-spin shrink-0" />
          <span>{status.reason || "依赖未就绪"}，正在自动安装（flutter pub get，冷装可能需要几分钟），装完自动启动…</span>
        </div>
      )}

      {status?.status === "starting" && (
        <div className="mx-2 my-1 text-[10px] text-muted-foreground bg-muted/50 rounded px-2 py-1 flex items-center gap-1.5">
          <Loader2 className="w-3 h-3 animate-spin shrink-0" />
          <span>正在启动移动预览（首次编译可能需要一两分钟）…</span>
        </div>
      )}

      {showLog && running && <MobileLog tid={tid} root={root ?? ""} />}

      {/* 渲染区：auto 流布局——不用 items-center + justify-center 包裹溢出内容
          （flex 居中会把手机壳顶部溢出顶进不可滚动区，"头部被压"就是它）；
          改用 padding + margin auto 居中，溢出方向可正常滚动。 */}
      <div className="flex-1 min-h-0 overflow-auto bg-zinc-100 dark:bg-zinc-900">
        {!root ? (
          <div className="min-h-full flex flex-col items-center justify-center gap-2 text-muted-foreground">
            <Smartphone className="w-10 h-10 text-muted-foreground/40" />
            <p className="text-sm">选择本机工作目录后可运行移动预览</p>
            <p className="text-xs text-muted-foreground/70">对话区左上角「选目录」→ 指向 Flutter 项目根（含 pubspec.yaml）</p>
          </div>
        ) : running && status?.mode === "web" && webUrl ? (
          /* L2 Web 壳：iframe 直连 flutter web-dev-server（同 Preview 运行模式）。 */
          <div className="w-full h-full bg-white">
            <iframe
              title="mobile-web-preview"
              sandbox="allow-scripts allow-forms allow-popups allow-modals allow-downloads"
              src={webUrl}
              className="w-full h-full"
            />
          </div>
        ) : running && status?.mode === "mirror" && useVideoStream ? (
          /* L1+ 视频流镜像（Android）：H264 SSE 流 → WebCodecs 解码 → canvas。
             比 PNG 帧泵快数倍（点击后 1.6–4s 出画面 vs 8–10s）。 */
          <VideoMirror
            tid={tid}
            root={root ?? ""}
            deviceId={status?.deviceId ?? ""}
            onFatal={fatalRef}
          />
        ) : running && status?.mode === "mirror" ? (
          /* L1 镜像：手机壳容器包帧图（margin auto 居中，溢出可滚动）。
             视口壳跟随 Studio 形态（android=Pixel / ios=iPhone），不手动切。 */
          <div
            className={`my-6 mx-auto relative bg-zinc-900 border-[10px] ${platform === "ios" ? "rounded-[2.2rem]" : "rounded-[1.4rem]"} border-zinc-800 dark:border-zinc-700 shadow-2xl overflow-hidden shrink-0`}
            style={{ width: shellSpec.w, height: shellSpec.h, maxWidth: "calc(100% - 16px)" }}
          >
            {tapPending && (
              /* 点击已注入、等画面更新（软渲染模拟器更新慢）：角标提示，
                 避免用户以为点击没反应而重复猛点。 */
              <div className="absolute top-2 right-2 z-10 flex items-center gap-1.5 bg-black/70 backdrop-blur rounded-full px-2.5 py-1 pointer-events-none">
                <Loader2 className="w-3 h-3 animate-spin text-emerald-400" />
                <span className="text-[10px] text-zinc-200">已注入 · 等待画面更新</span>
              </div>
            )}
            {frameUrl ? (
              /* 不换 key：img 原地换 src，浏览器解码新帧前持续显示旧帧——
                 换 key 会整元素重建（解码间隙黑屏）造成周期性闪烁。 */
              <img
                src={frameUrl}
                alt="设备屏幕镜像"
                title="点击画面与预览交互（注入到模拟器）"
                className="w-full h-full object-cover cursor-pointer"
                onLoad={() => {
                  const pending = pendingRevokeRef.current;
                  if (pending) {
                    pendingRevokeRef.current = null;
                    URL.revokeObjectURL(pending);
                  }
                }}
                onClick={(e) => {
                  // 交互注入：点击镜像 → 相对坐标 POST tap → 后端换算注入。
                  // tap 生效后画面更新可能要几秒（软渲染模拟器）：置位
                  // tapPending 显示「等待画面更新」提示，settle 秒后自动清除。
                  if (!tid || !root || tappingRef.current) return;
                  const rect = (e.target as HTMLImageElement).getBoundingClientRect();
                  const x = (e.clientX - rect.left) / rect.width;
                  const y = (e.clientY - rect.top) / rect.height;
                  tappingRef.current = true;
                  setTapPending(true);
                  api.workspace.mobileTap(tid, root, x, y)
                    .then((r) => {
                      const settle = typeof r?.settle === "number" ? r.settle : 6;
                      setTimeout(() => setTapPending(false), settle * 1000);
                    })
                    .catch(() => { setTapPending(false); })
                    .finally(() => { tappingRef.current = false; });
                }}
              />
            ) : (
              <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 text-zinc-400">
                <Eye className="w-8 h-8 text-zinc-600" />
                <p className="text-xs">等待首帧…</p>
              </div>
            )}
            {platform === "ios" && (
              <div className="absolute top-1.5 left-1/2 -translate-x-1/2 w-24 h-5 bg-zinc-900 rounded-full" />
            )}
          </div>
        ) : (
          <div className="min-h-full flex flex-col items-center justify-center gap-2 text-muted-foreground">
            {target === "web" ? <Globe className="w-10 h-10 text-muted-foreground/40" /> : devices === null ? <Loader2 className="w-8 h-8 text-muted-foreground/40 animate-spin" /> : <Smartphone className="w-10 h-10 text-muted-foreground/40" />}
            <p className="text-sm">
              {devices === null
                ? "正在检测设备…"
                : target && target !== "web"
                  ? "点「运行」开始在所选设备上预览"
                  : platformItems.length
                    ? "选择上方设备，点「运行」开始预览"
                    : `${form === "ios" ? "iOS" : "Android"} 平台暂未发现设备——可在上方选「Web 壳」用浏览器预览`}
            </p>
            <p className="text-xs text-muted-foreground/70">
              {devices === null
                ? "首次扫描需要几秒（flutter/adb/simctl 三路发现）"
                : target && target !== "web"
                  ? "运行中可点击镜像画面直接交互"
                  : platformItems.length
                    ? `已发现 ${platformItems.length} 台${form === "ios" ? "iOS" : "Android"}设备（${platformItems[0].name} 等），默认已选中`
                    : `插上${form === "ios" ? " iPhone 或启动 Xcode 模拟器" : "手机或启动 Android 模拟器"}后会自动出现在列表`}
            </p>
          </div>
        )}
      </div>
    </div>
  );
}

/** flutter run 启动日志面板（点「终端」图标展开）。 */
function MobileLog({ tid, root }: { tid: string; root: string }) {
  const [log, setLog] = useState<string>("");
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!tid || !root) return;
    api.workspace.mobileLogs(tid, root)
      .then((r) => setLog(r.log || "（暂无输出）"))
      .catch(() => setLog("（日志拉取失败）"));
  }, [tid, root, tick]);
  return (
    <div className="mx-2 my-1 border rounded-md bg-zinc-950 text-zinc-200 overflow-hidden shrink-0">
      <div className="flex items-center gap-1.5 px-2 py-1 border-b border-zinc-800">
        <Terminal className="w-3 h-3 text-zinc-500" />
        <span className="text-[10px] font-mono text-zinc-400 flex-1">flutter run 输出</span>
        <button className="text-[10px] text-zinc-500 hover:text-zinc-200" onClick={() => setTick((t) => t + 1)}>刷新</button>
      </div>
      <pre className="px-2 py-1.5 text-[10px] font-mono whitespace-pre-wrap max-h-40 overflow-auto">{log}</pre>
    </div>
  );
}

/** 空态图标导出（MobilePreview 未挂载时 LocalWorkbench 可用）。 */
export function MobilePreviewIcon() {
  return <Smartphone className="w-4 h-4" />;
}

/** --- 视频流镜像（L1+，Android H264 → WebCodecs → canvas）-------------------
 *
 * 数据链路：api.mobileStreamChunks（fetch SSE 流式读 + base64 解码）→
 * NAL 分帧（annexb 00 00 00 01 边界；SPS→decoder.configure，IDR/P→decode）→
 * VideoFrame 绘到 canvas。
 *
 * 帧率特性（软渲染模拟器）：静止画面无新帧（screenrecord 只编码变化帧，
 * 流里长时间静默属正常）；tap 后 1.6–4s 出新帧。
 */
function VideoMirror({
  tid,
  root,
  deviceId,
  onFatal,
}: {
  tid: string;
  root: string;
  deviceId: string;
  onFatal: () => void;
}) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [tapPending, setTapPending] = useState(false);
  const [frameCount, setFrameCount] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const tappingRef = useRef(false);

  // 流订阅 + 解码 + 渲染（设备/目录变化时重挂）。
  useEffect(() => {
    if (!tid || !root || !deviceId) return;
    let alive = true;
    let decoder: VideoDecoder | null = null;

    // --- NAL 解析：annexb 流 → 完整 NAL 单元序列 ---------------------------
    // 状态机：跨 chunk 累积 buffer，扫描 00 00 00 01 起始码切分。
    let buf = new Uint8Array(0);
    let bufOffset = 0; // 已消费位移（避免频繁 splice）

    const pushBytes = (chunk: Uint8Array) => {
      const next = new Uint8Array(buf.length - bufOffset + chunk.length);
      next.set(buf.subarray(bufOffset), 0);
      next.set(chunk, buf.length - bufOffset);
      buf = next;
      bufOffset = 0;
    };

    /** 取出 buffer 中所有完整 NAL（含 00 00 00 01 起始码，annexb 格式——
     *  EncodedVideoChunk 要求带起始码），返回 NAL 数组。 */
    const takeNals = (): { nals: Uint8Array[] } => {
      const nals: Uint8Array[] = [];
      // 扫描起始码位置
      const starts: number[] = [];
      for (let i = 0; i < buf.length - 4; i++) {
        if (buf[i] === 0 && buf[i + 1] === 0 && buf[i + 2] === 0 && buf[i + 3] === 1) {
          starts.push(i);
          i += 3;
        }
      }
      for (let s = 0; s < starts.length - 1; s++) {
        const start = starts[s];
        const end = starts[s + 1];
        if (end - start > 5) {
          nals.push(buf.subarray(start, end));
        }
      }
      // 尾部可能是不完整 NAL：只消费到最后一个完整边界
      if (starts.length >= 2) {
        bufOffset = starts[starts.length - 1];
      }
      return { nals };
    };

    const renderFrame = (frame: VideoFrame) => {
      const canvas = canvasRef.current;
      if (!canvas) {
        frame.close();
        return;
      }
      if (canvas.width !== frame.displayWidth || canvas.height !== frame.displayHeight) {
        canvas.width = frame.displayWidth;
        canvas.height = frame.displayHeight;
      }
      const ctx = canvas.getContext("2d");
      if (ctx) ctx.drawImage(frame, 0, 0);
      frame.close();
      setFrameCount((c) => c + 1);
    };

    const run = async () => {
      try {
        // 确保流会话已启动（复用幂等）
        await api.workspace.mobileStreamStart(tid, root, deviceId);
        if (!alive) return;

        // 解码回调
        const callbacks = {
          output: (frame: VideoFrame) => renderFrame(frame),
          error: (e: DOMException) => {
            setError(`解码失败：${e.message}`);
            onFatal();
          },
        };

        // 帧组装状态（跨 chunk 持续——参数集与 IDR 常分属不同 SSE 块，
        // 声明在循环内每个 chunk 都重置，key chunk 永远拼不齐 → 永不出帧）。
        const pendingKey: Uint8Array[] = [];  // IDR 前的参数集累积
        const flushKey = () => {
          if (pendingKey.length === 0 || !decoder) return;
          const total = pendingKey.reduce((n, a) => n + a.length, 0);
          const merged = new Uint8Array(total);
          let off = 0;
          for (const a of pendingKey) { merged.set(a, off); off += a.length; }
          decoder.decode(new EncodedVideoChunk({ type: "key", timestamp: performance.now(), data: merged }));
          pendingKey.length = 0;
        };

        for await (const chunk of api.workspace.mobileStreamChunks(tid, root)) {
          if (!alive) return;
          pushBytes(chunk);
          const { nals } = takeNals();
          if (nals.length === 0) continue;

          for (const nal of nals) {
            const type = (nal[4] ?? 0) & 0x1f; // nal[4]：起始码后第 1 字节
            if (type === 7) {
              // SPS → codec string（avc1.PPCCLL）configure 解码器
              const profile = nal[5];
              const constraint = nal[6];
              const level = nal[7];
              const codecStr = `avc1.${profile.toString(16).padStart(2, "0")}${constraint.toString(16).padStart(2, "0")}${level.toString(16).padStart(2, "0")}`;
              if (decoder) {
                try { decoder.close(); } catch { /* already closed */ }
              }
              decoder = new VideoDecoder(callbacks);
              decoder.configure({ codec: codecStr, optimizeForLatency: true });
              pendingKey.push(nal);
            } else if (type === 8) {
              // PPS 参数集：拼进下一个 key chunk
              pendingKey.push(nal);
            } else if (type === 5) {
              // IDR 关键帧：带参数集一起喂
              if (decoder) {
                pendingKey.push(nal);
                flushKey();
              }
            } else if (type === 1 && decoder) {
              // P 帧：直接 delta（段接续时参数集后可能直接来 P——decoder
              // 已 configure 就能解；pendingKey 若还有参数集是下一段的，留着）
              decoder.decode(new EncodedVideoChunk({ type: "delta", timestamp: performance.now(), data: nal }));
            }
          }
          // 解码器队列积压时排空（软渲染低帧率下不会积压，保险）
          if (decoder && decoder.decodeQueueSize > 8) {
            await new Promise((r) => setTimeout(r, 50));
          }
        }
      } catch (e) {
        if (alive) setError(e instanceof Error ? e.message : String(e));
      }
    };
    void run();

    return () => {
      alive = false;
      if (decoder) {
        try { decoder.close(); } catch { /* already closed */ }
      }
    };
  }, [tid, root, deviceId, onFatal]);

  // 流会话生命周期归父组件（stop 按钮停止移动预览时一并停流）——
  // 此处不卸载停流：切页签/hidden 重挂不该杀流（与 PNG 帧泵 keep-alive 一致），
  // 且 React StrictMode 双挂载会在开发期 stop 刚 start 的流。

  const onTap = (e: ReactMouseEvent<HTMLCanvasElement>) => {
    if (!tid || !root || tappingRef.current) return;
    const rect = (e.target as HTMLCanvasElement).getBoundingClientRect();
    const x = (e.clientX - rect.left) / rect.width;
    const y = (e.clientY - rect.top) / rect.height;
    tappingRef.current = true;
    setTapPending(true);
    api.workspace.mobileTap(tid, root, x, y)
      .then((r) => {
        const settle = typeof r?.settle === "number" ? r.settle : 4;
        setTimeout(() => setTapPending(false), settle * 1000);
      })
      .catch(() => setTapPending(false))
      .finally(() => { tappingRef.current = false; });
  };

  return (
    <div className="my-6 mx-auto relative bg-zinc-900 border-[10px] rounded-[1.4rem] border-zinc-800 dark:border-zinc-700 shadow-2xl overflow-hidden shrink-0"
      style={{ width: 412, height: 915, maxWidth: "calc(100% - 16px)" }}
    >
      {tapPending && (
        <div className="absolute top-2 right-2 z-10 flex items-center gap-1.5 bg-black/70 backdrop-blur rounded-full px-2.5 py-1 pointer-events-none">
          <Loader2 className="w-3 h-3 animate-spin text-emerald-400" />
          <span className="text-[10px] text-zinc-200">已注入 · 等待画面更新</span>
        </div>
      )}
      {error && (
        <div className="absolute top-2 left-2 z-10 max-w-[80%] text-[10px] text-destructive bg-destructive/10 rounded px-2 py-1 pointer-events-none">
          {error}
        </div>
      )}
      <canvas
        ref={canvasRef}
        onClick={onTap}
        title="点击画面与预览交互（注入到模拟器）"
        className="w-full h-full object-cover cursor-pointer bg-black"
      />
      {frameCount === 0 && !error && (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 text-zinc-400 pointer-events-none">
          <Loader2 className="w-8 h-8 text-zinc-600 animate-spin" />
          <p className="text-xs">等待视频流首帧…</p>
          <p className="text-[10px] text-zinc-600">静止画面不出帧，点击画面即可见更新</p>
        </div>
      )}
    </div>
  );
}

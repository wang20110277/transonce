// 工作台 SSH 远程容器——主机档案管理 + 多个远程 shell 会话的标签页。
//
// 职责边界（与 TerminalPanel 同构）：
// - 上半区（无活会话时占满）：SSH 主机列表——新建/编辑（凭证只写不读，
//   缺省=保留）、测试连接（probe 实测并 pin host key 指纹）、删除；
//   每台主机一键「连接」开远程交互 shell；
// - 下半区（有活会话时）：会话 tab 栏 + TerminalView（mode="ssh"），
//   keep-alive 常驻、hidden 切活跃 tab；关闭 tab = 断开连接；
// - 挂载/切租户时 sshSessionList 恢复该用户全部活连接（重开页面接回）。
// - 帧协议与本地终端完全一致（snapshot/output/exit），TerminalView 不感知
//   远程/本地差别，仅 API 前缀不同。
import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, Pencil, Plug, PlugZap, Plus, RefreshCw, Server, Trash2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Modal } from "../TeamSelect";
import { TerminalView } from "./TerminalView";
import { api } from "../../services/api";
import type { SshHost } from "../../types";

type SshTermTab = { sid: string; label: string; hostId: string };

type HostFormState = {
  open: boolean;
  editing: SshHost | null;
  name: string;
  hostname: string;
  port: string;
  username: string;
  authMode: "password" | "key";
  password: string;
  privateKey: string;
  passphrase: string;
  error: string | null;
  busy: boolean;
};

const EMPTY_FORM: HostFormState = {
  open: false, editing: null, name: "", hostname: "", port: "22", username: "root",
  authMode: "password", password: "", privateKey: "", passphrase: "", error: null, busy: false,
};

export function SshPanel({ tid, visible, hidden = false }: {
  tid: string;
  /** SSH tab 整体是否活跃（控制内部轮询）；false 时连接照活、轮询停。 */
  visible: boolean;
  /** keep-alive 隐藏（切离 SSH tab）：整个面板 DOM 保留。 */
  hidden?: boolean;
}) {
  const [hosts, setHosts] = useState<SshHost[]>([]);
  const [hostsLoading, setHostsLoading] = useState(false);
  const [hostsError, setHostsError] = useState<string | null>(null);
  const [form, setForm] = useState<HostFormState>(EMPTY_FORM);
  const [tabs, setTabs] = useState<SshTermTab[]>([]);
  const [activeSid, setActiveSid] = useState<string | null>(null);
  const [connectBusy, setConnectBusy] = useState<string | null>(null);
  const [connectError, setConnectError] = useState<string | null>(null);
  const tabsRef = useRef<SshTermTab[]>([]);
  tabsRef.current = tabs;

  const refreshHosts = useCallback(async () => {
    if (!tid) return;
    setHostsLoading(true);
    setHostsError(null);
    try {
      setHosts(await api.workspace.sshHosts(tid));
    } catch (e) {
      setHostsError(e instanceof Error ? e.message : String(e));
    } finally {
      setHostsLoading(false);
    }
  }, [tid]);

  // 挂载/切租户：拉主机列表 + 恢复活会话（重开页面接回远程 shell）。
  useEffect(() => {
    void refreshHosts();
    if (!tid) return;
    let cancelled = false;
    api.workspace.sshSessionList(tid)
      .then(({ items }) => {
        if (cancelled) return;
        const live = items.filter((s) => s.state === "running");
        if (live.length) {
          const restored = live.map((s) => ({
            sid: s.id,
            label: s.hostName || s.cwd.split("/").pop() || s.id.split(":").pop() || "SSH",
            hostId: s.hostId ?? "",
          }));
          setTabs(restored);
          setActiveSid((prev) => (restored.some((t) => t.sid === prev) ? prev : restored[0].sid));
        }
      })
      .catch(() => { /* 列表失败：主机区照常可用 */ });
    return () => {
      cancelled = true;
    };
  }, [tid, refreshHosts]);

  const removeTab = useCallback((sid: string) => {
    const rest = tabsRef.current.filter((t) => t.sid !== sid);
    setTabs(rest);
    setActiveSid((prev) => (prev === sid ? (rest[rest.length - 1]?.sid ?? null) : prev));
  }, []);

  const handleClose = useCallback(
    (sid: string) => {
      if (tid) void api.workspace.sshSessionClose(tid, sid).catch(() => {});
      removeTab(sid);
    },
    [tid, removeTab],
  );

  const connect = useCallback(async (host: SshHost) => {
    if (!tid || connectBusy) return;
    setConnectBusy(host.id);
    setConnectError(null);
    try {
      const res = await api.workspace.sshSessionOpen(tid, host.id);
      const info = res.info;
      setTabs((t) => [...t.filter((x) => x.sid !== info.id), { sid: info.id, label: host.name, hostId: host.id }]);
      setActiveSid(info.id);
    } catch (e) {
      setConnectError(e instanceof Error ? e.message : String(e));
    } finally {
      setConnectBusy(null);
    }
  }, [tid, connectBusy]);

  const probe = useCallback(async (host: SshHost) => {
    if (!tid) return;
    setConnectBusy(`probe:${host.id}`);
    setConnectError(null);
    try {
      await api.workspace.sshHostProbe(tid, host.id);
      await refreshHosts();
    } catch (e) {
      setConnectError(e instanceof Error ? e.message : String(e));
      await refreshHosts();
    } finally {
      setConnectBusy(null);
    }
  }, [tid, refreshHosts]);

  const removeHost = useCallback(async (host: SshHost) => {
    if (!tid) return;
    setConnectBusy(`del:${host.id}`);
    try {
      await api.workspace.sshHostDelete(tid, host.id);
      await refreshHosts();
    } catch (e) {
      setConnectError(e instanceof Error ? e.message : String(e));
    } finally {
      setConnectBusy(null);
    }
  }, [tid, refreshHosts]);

  const submitForm = async () => {
    if (!tid || form.busy) return;
    const name = form.name.trim();
    const hostname = form.hostname.trim();
    const username = form.username.trim();
    const port = parseInt(form.port || "22", 10);
    if (!name || !hostname || !username) {
      setForm((f) => ({ ...f, error: "名称 / 主机地址 / 用户名均必填" }));
      return;
    }
    if (!Number.isFinite(port) || port < 1 || port > 65535) {
      setForm((f) => ({ ...f, error: "端口取值 1-65535" }));
      return;
    }
    // 编辑态凭证缺省 = 保留（不传字段）；新建态必须给一种。
    const editing = form.editing !== null;
    const body: Record<string, unknown> = { name, hostname, port, username };
    const hasCred = (form.password.trim() ? 1 : 0) + (form.privateKey.trim() ? 1 : 0) > 0;
    if (!editing && !hasCred) {
      setForm((f) => ({ ...f, error: "新建主机需要密码或私钥其中一种凭证" }));
      return;
    }
    if (form.password.trim()) body.password = form.password;
    if (form.privateKey.trim()) body.privateKey = form.privateKey;
    if (form.passphrase.trim()) body.privateKeyPassphrase = form.passphrase;
    setForm((f) => ({ ...f, busy: true, error: null }));
    try {
      if (editing && form.editing) {
        await api.workspace.sshHostUpdate(tid, form.editing.id, body);
      } else {
        await api.workspace.sshHostCreate(tid, body as never);
      }
      setForm(EMPTY_FORM);
      await refreshHosts();
    } catch (e) {
      setForm((f) => ({ ...f, error: e instanceof Error ? e.message : String(e), busy: false }));
    }
  };

  const hasSessions = tabs.length > 0;

  return (
    <div hidden={hidden} className="flex-1 min-w-0 flex flex-col bg-[#0d0d12]">
      {/* 会话 tab 栏（有活会话时显示；与 TerminalPanel 同构） */}
      {hasSessions && (
        <div className="flex items-center gap-1 px-2 h-9 border-b border-zinc-800/80 text-[11px] text-zinc-400 shrink-0 overflow-x-auto">
          <Server className="w-3.5 h-3.5 text-emerald-400/80 shrink-0" />
          {tabs.map((t) => {
            const active = t.sid === activeSid;
            return (
              <div
                key={t.sid}
                title={`远程会话 ${t.sid.split(":").pop()}`}
                className={`group flex items-center gap-1 rounded px-2 py-0.5 shrink-0 border transition-colors ${
                  active
                    ? "bg-zinc-800 text-zinc-100 border-zinc-700"
                    : "text-zinc-400 hover:text-zinc-200 border-transparent hover:bg-zinc-800/50"
                }`}
              >
                <button className="truncate max-w-[120px]" onClick={() => setActiveSid(t.sid)}>
                  {t.label}
                </button>
                <button
                  className={`${active ? "" : "opacity-0 group-hover:opacity-100"} text-zinc-500 hover:text-rose-400 transition-opacity`}
                  title="断开远程会话"
                  onClick={() => handleClose(t.sid)}
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            );
          })}
          <button
            className="flex items-center justify-center w-5 h-5 rounded text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800 shrink-0"
            title="回到主机列表（另选主机连接）"
            onClick={() => setActiveSid(null)}
          >
            <Plus className="w-3.5 h-3.5 rotate-45" />
          </button>
          <div className="flex-1" />
        </div>
      )}

      {/* 主机列表（无会话或用户显式收起会话时显示） */}
      {(!hasSessions || activeSid === null) && (
        <div className="flex-1 min-h-0 overflow-auto">
          <div className="flex items-center gap-2 px-3 py-2 border-b border-zinc-800/80 text-[11px] text-zinc-400 shrink-0 sticky top-0 bg-[#0d0d12] z-10">
            <Server className="w-3.5 h-3.5 text-emerald-400/80" />
            <span className="font-medium text-zinc-300">SSH 远程主机</span>
            <span className="text-zinc-500">· {hosts.length} 台</span>
            <div className="flex-1" />
            <button
              className="text-zinc-400 hover:text-zinc-100"
              title="刷新主机列表"
              onClick={() => void refreshHosts()}
              disabled={hostsLoading}
            >
              {hostsLoading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
            </button>
            <Button
              variant="outline"
              size="sm"
              className="h-6 text-[11px]"
              onClick={() => setForm({ ...EMPTY_FORM, open: true })}
            >
              <Plus className="w-3 h-3" /> 添加主机
            </Button>
          </div>

          {hostsError && <p className="px-3 py-2 text-[11px] text-destructive">{hostsError}</p>}
          {connectError && <p className="px-3 py-2 text-[11px] text-destructive border-b border-zinc-800/50">{connectError}</p>}

          {!hostsLoading && !hosts.length && (
            <div className="flex flex-col items-center justify-center gap-3 py-12 text-zinc-500">
              <Server className="w-8 h-8" />
              <p className="text-xs">还没有 SSH 主机</p>
              <Button variant="outline" size="sm" onClick={() => setForm({ ...EMPTY_FORM, open: true })}>
                <Plus className="w-3.5 h-3.5" /> 添加主机
              </Button>
            </div>
          )}

          <div className="divide-y divide-zinc-800/50">
            {hosts.map((h) => (
              <div key={h.id} className="group px-3 py-2.5 hover:bg-zinc-900/50 transition-colors">
                <div className="flex items-center gap-2">
                  <Plug className={`w-3.5 h-3.5 shrink-0 ${h.lastProbeOk === true ? "text-emerald-400" : h.lastProbeOk === false ? "text-rose-400" : "text-zinc-500"}`} />
                  <div className="min-w-0 flex-1">
                    <p className="text-xs font-medium text-zinc-200 truncate">
                      {h.name}
                      <span className="ml-1.5 text-zinc-500 font-normal">{h.username}@{h.hostname}:{h.port}</span>
                    </p>
                    <p className="text-[10px] text-zinc-500 truncate">
                      {h.authType === "key" ? "私钥认证" : "密码认证"}
                      {h.hostKeyFingerprint ? " · host key 已信任" : " · 未信任 host key"}
                      {h.lastProbeOk === true && " · 最近测试通过"}
                      {h.lastProbeOk === false && h.lastProbeError ? ` · ${h.lastProbeError.slice(0, 80)}` : ""}
                    </p>
                  </div>
                  <Button
                    variant="outline"
                    size="sm"
                    className="h-6 text-[11px]"
                    title={h.hostKeyFingerprint ? "连接并打开远程终端" : "先测试连接信任 host key，才能开终端"}
                    disabled={connectBusy === h.id || !h.hostKeyFingerprint}
                    onClick={() => void connect(h)}
                  >
                    {connectBusy === h.id ? <Loader2 className="w-3 h-3 animate-spin" /> : <PlugZap className="w-3 h-3" />}
                    连接
                  </Button>
                  <button
                    className="w-6 h-6 rounded flex items-center justify-center text-zinc-500 hover:text-zinc-200 shrink-0"
                    title="测试连接（实测拨号 + 认证）"
                    disabled={connectBusy === `probe:${h.id}`}
                    onClick={() => void probe(h)}
                  >
                    {connectBusy === `probe:${h.id}` ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
                  </button>
                  <button
                    className="w-6 h-6 rounded flex items-center justify-center text-zinc-500 hover:text-zinc-200 shrink-0"
                    title="编辑主机"
                    onClick={() => setForm({
                      ...EMPTY_FORM, open: true, editing: h,
                      name: h.name, hostname: h.hostname, port: String(h.port), username: h.username,
                      authMode: h.authType === "key" ? "key" : "password",
                    })}
                  >
                    <Pencil className="w-3.5 h-3.5" />
                  </button>
                  <button
                    className="w-6 h-6 rounded flex items-center justify-center text-zinc-500 hover:text-rose-400 shrink-0"
                    title="删除主机档案"
                    disabled={connectBusy === `del:${h.id}`}
                    onClick={() => void removeHost(h)}
                  >
                    {connectBusy === `del:${h.id}` ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Trash2 className="w-3.5 h-3.5" />}
                  </button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* 远程会话区：多 TerminalView 常驻，hidden 切活跃 tab（keep-alive）。
          主机列表显示时（activeSid === null）会话全部隐藏但照活。 */}
      <div className={hasSessions && activeSid !== null ? "flex-1 min-h-0 flex" : "flex-1 min-h-0 flex absolute invisible pointer-events-none"}>
        {tabs.map((t) => (
          <TerminalView
            key={t.sid}
            tid={tid}
            sid={t.sid}
            mode="ssh"
            visible={visible && t.sid === activeSid}
            hidden={t.sid !== activeSid}
            onClose={() => handleClose(t.sid)}
          />
        ))}
      </div>

      {/* 新建/编辑主机弹窗 */}
      {form.open && (
        <Modal
          title={form.editing ? "编辑 SSH 主机" : "添加 SSH 主机"}
          onClose={() => (form.busy ? undefined : setForm(EMPTY_FORM))}
        >
          <div className="space-y-3 text-sm">
            <p className="text-muted-foreground">
              {form.editing
                ? "凭证留空 = 保留已存值。保存后建议「测试连接」确认连通。"
                : "保存时将实测连接并信任该主机的 host key（指纹入库，之后连接只接受该指纹）。"}
            </p>
            <div className="grid grid-cols-2 gap-3">
              <label className="block space-y-1">
                <span className="text-xs text-muted-foreground">名称</span>
                <input
                  autoFocus
                  value={form.name}
                  onChange={(e) => setForm((f) => ({ ...f, name: e.target.value, error: null }))}
                  placeholder="如：生产跳板机"
                  className="w-full rounded-lg border bg-background px-3 py-2 text-sm outline-none focus:ring-1 focus:ring-ring"
                />
              </label>
              <label className="block space-y-1">
                <span className="text-xs text-muted-foreground">端口</span>
                <input
                  value={form.port}
                  onChange={(e) => setForm((f) => ({ ...f, port: e.target.value, error: null }))}
                  placeholder="22"
                  className="w-full rounded-lg border bg-background px-3 py-2 text-sm outline-none focus:ring-1 focus:ring-ring"
                />
              </label>
            </div>
            <label className="block space-y-1">
              <span className="text-xs text-muted-foreground">主机地址</span>
              <input
                value={form.hostname}
                onChange={(e) => setForm((f) => ({ ...f, hostname: e.target.value, error: null }))}
                placeholder="IP 或域名"
                className="w-full rounded-lg border bg-background px-3 py-2 text-sm outline-none focus:ring-1 focus:ring-ring"
              />
            </label>
            <label className="block space-y-1">
              <span className="text-xs text-muted-foreground">用户名</span>
              <input
                value={form.username}
                onChange={(e) => setForm((f) => ({ ...f, username: e.target.value, error: null }))}
                placeholder="root"
                className="w-full rounded-lg border bg-background px-3 py-2 text-sm outline-none focus:ring-1 focus:ring-ring"
              />
            </label>
            <div className="flex items-center gap-2 text-xs text-muted-foreground">
              <span>认证方式</span>
              <div className="flex rounded-lg border p-0.5">
                <button
                  onClick={() => setForm((f) => ({ ...f, authMode: "password" }))}
                  className={`rounded-md px-2.5 py-1 ${form.authMode === "password" ? "bg-primary text-primary-foreground" : "hover:text-foreground"}`}
                >
                  密码
                </button>
                <button
                  onClick={() => setForm((f) => ({ ...f, authMode: "key" }))}
                  className={`rounded-md px-2.5 py-1 ${form.authMode === "key" ? "bg-primary text-primary-foreground" : "hover:text-foreground"}`}
                >
                  私钥
                </button>
              </div>
            </div>
            {form.authMode === "password" ? (
              <label className="block space-y-1">
                <span className="text-xs text-muted-foreground">密码{form.editing ? "（留空 = 保留）" : ""}</span>
                <input
                  type="password"
                  value={form.password}
                  onChange={(e) => setForm((f) => ({ ...f, password: e.target.value, error: null }))}
                  className="w-full rounded-lg border bg-background px-3 py-2 text-sm outline-none focus:ring-1 focus:ring-ring"
                />
              </label>
            ) : (
              <>
                <label className="block space-y-1">
                  <span className="text-xs text-muted-foreground">私钥（PEM / OpenSSH 文本）{form.editing ? "（留空 = 保留）" : ""}</span>
                  <textarea
                    rows={5}
                    value={form.privateKey}
                    onChange={(e) => setForm((f) => ({ ...f, privateKey: e.target.value, error: null }))}
                    placeholder={"-----BEGIN OPENSSH PRIVATE KEY-----\n…"}
                    className="w-full rounded-lg border bg-background px-3 py-2 text-xs font-mono outline-none focus:ring-1 focus:ring-ring"
                  />
                </label>
                <label className="block space-y-1">
                  <span className="text-xs text-muted-foreground">私钥口令（可选，加密私钥时）</span>
                  <input
                    type="password"
                    value={form.passphrase}
                    onChange={(e) => setForm((f) => ({ ...f, passphrase: e.target.value }))}
                    className="w-full rounded-lg border bg-background px-3 py-2 text-sm outline-none focus:ring-1 focus:ring-ring"
                  />
                </label>
              </>
            )}
            {form.error && <p className="text-xs text-destructive">{form.error}</p>}
            <div className="flex justify-end gap-2">
              <Button variant="outline" size="sm" disabled={form.busy} onClick={() => setForm(EMPTY_FORM)}>取消</Button>
              <Button size="sm" disabled={form.busy} onClick={() => void submitForm()}>
                {form.busy && <Loader2 className="w-3.5 h-3.5 mr-1 animate-spin" />}
                {form.editing ? "保存修改" : "保存并测试连接"}
              </Button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}

import { useEffect, useState, type FC, type ReactNode } from "react";
import {
  Gitlab, Server, Database, Plus, Pencil, Trash2, Loader2, RefreshCw,
  CheckCircle2, Zap, Boxes, ShieldAlert, ExternalLink, TriangleAlert, Activity,
} from "lucide-react";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { PageHeader, EmptyState, Pill, timeAgo } from "../components/common";
import { Modal } from "../components/TeamSelect";
import { api } from "../services/api";
import { useSession } from "../lib/session";
import { refreshWorkspace, useWorkspace } from "../lib/store";
import type {
  GitlabConnection, IntegrationsSummary, JenkinsConnection, StorageEndpointView,
  PrometheusEndpointView,
} from "../types";

export function Integrations() {
  const tenant = useSession((s) => s.currentTenant)!;
  const tid = tenant.tenant.id;
  const gitlabConnections = useWorkspace((s) => s.connections);
  const jenkinsConnections = useWorkspace((s) => s.jenkinsConnections);
  const [summary, setSummary] = useState<IntegrationsSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [gitlabModal, setGitlabModal] = useState<{ conn: GitlabConnection | null } | null>(null);
  const [jenkinsModal, setJenkinsModal] = useState<{ conn: JenkinsConnection | null } | null>(null);
  const [storageModal, setStorageModal] = useState<{ endpoint: StorageEndpointView | null } | null>(null);
  const [prometheusModal, setPrometheusModal] = useState<{ endpoint: PrometheusEndpointView | null } | null>(null);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      setSummary(await api.integrations.summary(tid));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [tid]);

  // workspace store 里的连接（CodeRepos/Pipelines 共用）先到，页头即时可用；
  // summary 到达后补全存储段与 canManage。
  const gitlab = summary?.gitlab ?? gitlabConnections;
  const jenkins = summary?.jenkins ?? jenkinsConnections;
  const canManage = summary?.canManage ?? { gitlab: false, jenkins: false, storage: false, prometheus: false };

  const activate = async (kind: "gitlab" | "jenkins", name: string, cid: string) => {
    setError(null);
    setNotice(null);
    try {
      await api.integrations.activate(tid, kind, cid);
      setNotice(`已把 ${name} 设为${kind === "gitlab" ? " GitLab" : " Jenkins"} 激活连接`);
      await Promise.all([load(), refreshWorkspace()]);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <div className="space-y-5">
      <PageHeader
        title="集成配置"
        description="GitLab、Jenkins、对象存储（MinIO）与监控（Prometheus）的统一配置入口：各业务页面读取这里的激活配置。"
        actions={
          <Button variant="outline" size="sm" onClick={load}>
            {loading ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : <RefreshCw className="w-4 h-4 mr-2" />} 刷新
          </Button>
        }
      />

      {error && <div className="text-sm text-destructive bg-destructive/10 rounded-lg px-4 py-2">{error}</div>}
      {notice && <div className="text-sm text-emerald-700 dark:text-emerald-400 bg-emerald-500/10 rounded-lg px-4 py-2">{notice}</div>}

      <div className="rounded-lg border bg-blue-50/60 dark:bg-blue-950/20 border-blue-200 dark:border-blue-900 p-3 flex gap-2 text-xs text-blue-800 dark:text-blue-300">
        <ShieldAlert className="w-4 h-4 shrink-0" />
        <p>
          每类集成同一时间只有一条<b>激活</b>连接；代码仓库同步、流水线 Jenkins 绑定默认使用激活连接。
          密钥加密存储，接口只返回掩码。
        </p>
      </div>

      {/* GitLab */}
      <IntegrationSection
        icon={<Gitlab className="w-4.5 h-4.5" />}
        tone="orange"
        title="GitLab 代码仓库"
        description={summary ? `${gitlab.length} 个连接 · ${gitlab.filter((c) => c.isActive).length} 个激活` : "代码仓库集成"}
        items={gitlab.map((c) => ({
          id: c.id,
          name: c.name,
          href: c.baseUrl ?? undefined,
          lines: [
            `${c.baseUrl ?? ""}${c.account ? ` · 令牌身份 ${c.account}` : ""}`,
            `${c.repoCount ?? 0} 个代码库 · 令牌 ${c.hasToken ? c.tokenMasked : "未配置"}`,
            `上次同步 ${c.lastSyncAt ? timeAgo(c.lastSyncAt) : "从未"}`,
          ],
          isActive: !!c.isActive,
          status: c.status,
          lastError: c.lastError ?? undefined,
        }))}
        canManage={canManage.gitlab}
        onAdd={() => setGitlabModal({ conn: null })}
        onEdit={(id) => setGitlabModal({ conn: gitlab.find((c) => c.id === id) ?? null })}
        onActivate={(id, name) => activate("gitlab", name, id)}
        onRemove={async (id, name) => {
          if (!confirm(`删除连接「${name}」？已同步的代码库与权限记录会一并删除。`)) return;
          try {
            await api.integrations.removeGitlab(tid, id);
            await Promise.all([load(), refreshWorkspace()]);
          } catch (e) {
            setError(e instanceof Error ? e.message : String(e));
          }
        }}
        addLabel="关联 GitLab"
      />

      {/* Jenkins */}
      <IntegrationSection
        icon={<Server className="w-4.5 h-4.5" />}
        tone="blue"
        title="Jenkins 持续集成"
        description={summary ? `${jenkins.length} 个连接 · ${jenkins.filter((c) => c.isActive).length} 个激活` : "CI 集成"}
        items={jenkins.map((c) => ({
          id: c.id,
          name: c.name,
          href: c.baseUrl ?? undefined,
          lines: [
            `${c.baseUrl ?? ""}${c.account ? ` · 账号 ${c.account}` : ` · ${c.username ?? ""}`}`,
            `${c.boundPipelines ?? 0} 条流水线 · 令牌 ${c.hasToken ? c.tokenMasked : "未配置"}`,
            `上次校验 ${c.lastSyncAt ? timeAgo(c.lastSyncAt) : "从未"}`,
          ],
          isActive: !!c.isActive,
          status: c.status,
          lastError: c.lastError ?? undefined,
        }))}
        canManage={canManage.jenkins}
        onAdd={() => setJenkinsModal({ conn: null })}
        onEdit={(id) => setJenkinsModal({ conn: jenkins.find((c) => c.id === id) ?? null })}
        onActivate={(id, name) => activate("jenkins", name, id)}
        onRemove={async (id, name) => {
          if (!confirm(`删除连接「${name}」？已绑定的流水线会回到模拟执行。`)) return;
          try {
            await api.integrations.removeJenkins(tid, id);
            await Promise.all([load(), refreshWorkspace()]);
          } catch (e) {
            setError(e instanceof Error ? e.message : String(e));
          }
        }}
        addLabel="关联 Jenkins"
      />

      {/* MinIO 存储 */}
      <StorageSection
        summary={summary}
        canManage={canManage.storage}
        onAdd={() => setStorageModal({ endpoint: null })}
        onEdit={(e) => setStorageModal({ endpoint: e })}
        onActivate={async (e) => {
          setError(null);
          setNotice(null);
          try {
            const res = await api.integrations.activateStorage(tid, e.id);
            setNotice(
              res.reachable
                ? `已激活 ${e.name}（存储可用，桶不存在时会自动创建）`
                : `已激活 ${e.name}，但当前无法连通对象存储（制品上传会受影响）`,
            );
            await load();
          } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
          }
        }}
        onRemove={async (e) => {
          if (!confirm(`删除存储端点「${e.name}」？`)) return;
          try {
            await api.integrations.removeStorage(tid, e.id);
            await load();
          } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
          }
        }}
      />

      {/* Prometheus 监控 */}
      <PrometheusSection
        summary={summary}
        canManage={canManage.prometheus}
        onAdd={() => setPrometheusModal({ endpoint: null })}
        onEdit={(e) => setPrometheusModal({ endpoint: e })}
        onActivate={async (e) => {
          setError(null);
          setNotice(null);
          try {
            const res = await api.integrations.activatePrometheus(tid, e.id);
            setNotice(
              res.reachable
                ? `已激活 ${e.name}（Prometheus ${res.version ?? ""} 可达）`
                : `已激活 ${e.name}，但当前无法连通 Prometheus（监控查询与告警同步会受影响）`,
            );
            await load();
          } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
          }
        }}
        onRemove={async (e) => {
          if (!confirm(`删除 Prometheus 端点「${e.name}」？`)) return;
          try {
            await api.integrations.removePrometheus(tid, e.id);
            await load();
          } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
          }
        }}
      />

      {gitlabModal && (
        <GitlabConnModal
          conn={gitlabModal.conn}
          onClose={() => setGitlabModal(null)}
          onSaved={async () => { setGitlabModal(null); await Promise.all([load(), refreshWorkspace()]); }}
        />
      )}
      {jenkinsModal && (
        <JenkinsConnModal
          conn={jenkinsModal.conn}
          onClose={() => setJenkinsModal(null)}
          onSaved={async () => { setJenkinsModal(null); await Promise.all([load(), refreshWorkspace()]); }}
        />
      )}
      {storageModal && (
        <StorageEndpointModal
          endpoint={storageModal.endpoint}
          onClose={() => setStorageModal(null)}
          onSaved={async () => { setStorageModal(null); await load(); }}
        />
      )}
      {prometheusModal && (
        <PrometheusEndpointModal
          endpoint={prometheusModal.endpoint}
          onClose={() => setPrometheusModal(null)}
          onSaved={async () => { setPrometheusModal(null); await load(); }}
        />
      )}
    </div>
  );
}

// --- 通用连接分节 -----------------------------------------------------------

type SectionItem = {
  id: string;
  name: string;
  href?: string;
  lines: string[];
  isActive: boolean;
  status?: string;
  lastError?: string;
};

const IntegrationSection: FC<{
  icon: ReactNode;
  tone: "orange" | "blue";
  title: string;
  description: string;
  items: SectionItem[];
  canManage: boolean;
  onAdd: () => void;
  onEdit: (id: string) => void;
  onActivate: (id: string, name: string) => void;
  onRemove: (id: string, name: string) => Promise<void>;
  addLabel: string;
}> = ({ icon, tone, title, description, items, canManage, onAdd, onEdit, onActivate, onRemove, addLabel }) => {
  const toneCls = tone === "orange"
    ? "bg-orange-500/10 text-orange-600"
    : "bg-blue-500/10 text-blue-600";
  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-sm font-semibold text-muted-foreground flex items-center gap-1.5">
            <span className={`w-7 h-7 rounded-lg flex items-center justify-center ${toneCls}`}>{icon}</span>
            {title}
          </h2>
          <p className="text-[11px] text-muted-foreground mt-1 ml-8.5">{description}</p>
        </div>
        {canManage && (
          <Button size="sm" variant="outline" onClick={onAdd}><Plus className="w-4 h-4 mr-1.5" /> {addLabel}</Button>
        )}
      </div>
      {!items.length ? (
        <EmptyState
          icon={GitBranchIcon}
          title={`还没有${title}`}
          description={canManage ? "关联后各业务页面将读取这里激活的配置。" : "请联系租户管理员或 DevOps 配置。"}
        />
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
          {items.map((it) => (
            <Card key={it.id} className="p-4">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <p className="font-semibold flex items-center gap-2 truncate">
                    {it.name}
                    {it.isActive ? <Pill tone="green"><Zap className="w-3 h-3 mr-1 inline" />激活</Pill> : <Pill tone="gray">备用</Pill>}
                    {it.status === "error" && <Pill tone="rose">异常</Pill>}
                  </p>
                  {it.lines.map((l, i) => (
                    <p key={i} className="text-[11px] text-muted-foreground truncate mt-0.5" title={l}>{l}</p>
                  ))}
                  {it.href && (
                    <a href={it.href} target="_blank" rel="noreferrer" className="text-[11px] text-primary hover:underline inline-flex items-center gap-1 mt-1">
                      {it.href} <ExternalLink className="w-3 h-3" />
                    </a>
                  )}
                </div>
                {canManage && (
                  <div className="flex gap-1 shrink-0">
                    {!it.isActive && (
                      <Button variant="ghost" size="sm" className="h-8 text-xs" title="设为激活连接" onClick={() => onActivate(it.id, it.name)}>
                        <Zap className="w-3.5 h-3.5 mr-1" /> 激活
                      </Button>
                    )}
                    <Button variant="ghost" size="icon" className="h-8 w-8" onClick={() => onEdit(it.id)}><Pencil className="w-4 h-4" /></Button>
                    <Button variant="ghost" size="icon" className="h-8 w-8 text-destructive" onClick={() => onRemove(it.id, it.name)}><Trash2 className="w-4 h-4" /></Button>
                  </div>
                )}
              </div>
              {it.status === "error" && it.lastError && (
                <p className="mt-2 text-[11px] text-destructive truncate" title={it.lastError}>{it.lastError}</p>
              )}
            </Card>
          ))}
        </div>
      )}
    </section>
  );
};

// GitBranch 图标占位（lucide 里 Gitlab 已用，分节空态用分支图标更贴切）
const GitBranchIcon = Boxes;

// --- 存储分节 ---------------------------------------------------------------

const StorageSection: FC<{
  summary: IntegrationsSummary | null;
  canManage: boolean;
  onAdd: () => void;
  onEdit: (e: StorageEndpointView) => void;
  onActivate: (e: StorageEndpointView) => Promise<void>;
  onRemove: (e: StorageEndpointView) => Promise<void>;
}> = ({ summary, canManage, onAdd, onEdit, onActivate, onRemove }) => {
  const storage = summary?.storage ?? null;
  const endpoints = (storage?.endpoints ?? []) as StorageEndpointView[];
  const activeId = storage?.activeEndpoint ?? null;
  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-sm font-semibold text-muted-foreground flex items-center gap-1.5">
            <span className="w-7 h-7 rounded-lg bg-emerald-500/10 text-emerald-600 flex items-center justify-center">
              <Database className="w-4.5 h-4.5" />
            </span>
            对象存储（MinIO）
          </h2>
          <p className="text-[11px] text-muted-foreground mt-1 ml-8.5">
            制品文件的上传/下载只走激活端点；未配置激活端点时相关功能将直接报错并引导到本页。
          </p>
        </div>
        {canManage && (
          <Button size="sm" variant="outline" onClick={onAdd}><Plus className="w-4 h-4 mr-1.5" /> 添加端点</Button>
        )}
      </div>
      {storage === null ? (
        <p className="text-xs text-muted-foreground">存储配置仅超级管理员可见。</p>
      ) : !endpoints.length ? (
        <EmptyState
          icon={Database}
          title="还没有落库的存储端点"
          description="尚未配置对象存储——制品上传/下载、工作区发布等能力不可用，请添加并激活端点。"
        />
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
          {endpoints.map((e) => {
            const is_active = e.id === activeId;
            return (
              <Card key={e.id} className="p-4">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="font-semibold flex items-center gap-2 truncate">
                      {e.name}
                      {is_active ? <Pill tone="green"><Zap className="w-3 h-3 mr-1 inline" />激活</Pill> : <Pill tone="gray">备用</Pill>}
                    </p>
                    <p className="text-[11px] text-muted-foreground truncate mt-0.5 font-mono">
                      {e.useTls ? "https" : "http"}://{e.endpoint}
                    </p>
                    <p className="text-[11px] text-muted-foreground mt-0.5">
                      桶 {e.bucket} · 密钥 {e.hasSecretKey ? e.secretKeyMasked : "未配置"}
                    </p>
                  </div>
                  {canManage && (
                    <div className="flex gap-1 shrink-0">
                      {!is_active && (
                        <Button variant="ghost" size="sm" className="h-8 text-xs" title="设为激活端点" onClick={() => onActivate(e)}>
                          <Zap className="w-3.5 h-3.5 mr-1" /> 激活
                        </Button>
                      )}
                      <Button variant="ghost" size="icon" className="h-8 w-8" onClick={() => onEdit(e)}><Pencil className="w-4 h-4" /></Button>
                      <Button variant="ghost" size="icon" className="h-8 w-8 text-destructive" onClick={() => onRemove(e)}><Trash2 className="w-4 h-4" /></Button>
                    </div>
                  )}
                </div>
              </Card>
            );
          })}
          {!storage.configured && (
            <div className="lg:col-span-2 rounded-lg border border-amber-300/60 bg-amber-50/50 dark:bg-amber-950/20 dark:border-amber-800/50 px-3 py-2 text-xs text-amber-700 dark:text-amber-400 flex items-center gap-1.5">
              <TriangleAlert className="w-3.5 h-3.5 shrink-0" />
              当前没有激活端点——制品上传/下载与工作区发布将报「对象存储未配置」，请激活上方任一端点。
            </div>
          )}
        </div>
      )}
    </section>
  );
};

// --- 连接弹窗（GitLab / Jenkins / 存储）-------------------------------------

function GitlabConnModal({ conn, onClose, onSaved }: { conn: GitlabConnection | null; onClose: () => void; onSaved: () => Promise<void> }) {
  const tenant = useSession((s) => s.currentTenant)!;
  const [form, setForm] = useState({
    name: conn?.name ?? "",
    baseUrl: conn?.baseUrl ?? "",
    token: "",
    insecureTls: conn?.insecureTls ?? false,
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const body = { name: form.name, baseUrl: form.baseUrl, insecureTls: form.insecureTls };
      if (conn) await api.integrations.updateGitlab(tenant.tenant.id, conn.id, { ...body, token: form.token || undefined });
      else await api.integrations.createGitlab(tenant.tenant.id, { ...body, token: form.token });
      await onSaved();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={conn ? `编辑 GitLab 连接：${conn.name}` : "关联 GitLab"} onClose={onClose} wide>
      <div className="space-y-3">
        <div>
          <label className="text-sm font-medium">连接名称</label>
          <Input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="mt-1.5" placeholder="例如：公司 GitLab" />
        </div>
        <div>
          <label className="text-sm font-medium">GitLab 地址</label>
          <Input value={form.baseUrl} onChange={(e) => setForm({ ...form, baseUrl: e.target.value })} className="mt-1.5" placeholder="http://182.92.151.228" />
        </div>
        <div>
          <label className="text-sm font-medium">访问令牌 <span className="text-muted-foreground font-normal">（建议只读 read_api 权限）</span></label>
          <Input type="password" value={form.token} onChange={(e) => setForm({ ...form, token: e.target.value })} className="mt-1.5"
            placeholder={conn ? `当前 ${conn.tokenMasked ?? "未配置"}，留空保持不变` : "加密存储，接口只返回掩码"} />
        </div>
        <label className="flex items-center gap-2 text-sm cursor-pointer">
          <input type="checkbox" checked={form.insecureTls} onChange={(e) => setForm({ ...form, insecureTls: e.target.checked })} className="accent-primary" />
          自签名 / IP 证书（跳过 TLS 校验）
        </label>
        {error && <p className="text-sm text-destructive">{error}</p>}
        <div className="flex justify-end gap-2 border-t pt-3">
          <Button variant="ghost" onClick={onClose}>取消</Button>
          <Button onClick={save} disabled={busy || !form.name.trim() || !form.baseUrl.trim() || (!conn && !form.token.trim())}>
            {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : "保存并测试"}
          </Button>
        </div>
      </div>
    </Modal>
  );
}

function JenkinsConnModal({ conn, onClose, onSaved }: { conn: JenkinsConnection | null; onClose: () => void; onSaved: () => Promise<void> }) {
  const tenant = useSession((s) => s.currentTenant)!;
  const [form, setForm] = useState({
    name: conn?.name ?? "",
    baseUrl: conn?.baseUrl ?? "",
    username: conn?.username ?? "",
    token: "",
    insecureTls: conn?.insecureTls ?? false,
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const body = { name: form.name, baseUrl: form.baseUrl, username: form.username, insecureTls: form.insecureTls };
      if (conn) await api.integrations.updateJenkins(tenant.tenant.id, conn.id, { ...body, token: form.token || undefined });
      else await api.integrations.createJenkins(tenant.tenant.id, { ...body, token: form.token });
      await onSaved();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={conn ? `编辑 Jenkins 连接：${conn.name}` : "关联 Jenkins"} onClose={onClose} wide>
      <div className="space-y-3">
        <div>
          <label className="text-sm font-medium">连接名称</label>
          <Input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="mt-1.5" placeholder="例如：公司 Jenkins" />
        </div>
        <div>
          <label className="text-sm font-medium">Jenkins 地址</label>
          <Input value={form.baseUrl} onChange={(e) => setForm({ ...form, baseUrl: e.target.value })} className="mt-1.5" placeholder="http://182.92.151.228:8080" />
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="text-sm font-medium">用户名</label>
            <Input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} className="mt-1.5" placeholder="Jenkins 账号" />
          </div>
          <div>
            <label className="text-sm font-medium">API Token</label>
            <Input type="password" value={form.token} onChange={(e) => setForm({ ...form, token: e.target.value })} className="mt-1.5"
              placeholder={conn ? `当前 ${conn.tokenMasked ?? "未配置"}，留空保持不变` : "在 Jenkins 用户设置 → API Token 生成"} />
          </div>
        </div>
        <label className="flex items-center gap-2 text-sm cursor-pointer">
          <input type="checkbox" checked={form.insecureTls} onChange={(e) => setForm({ ...form, insecureTls: e.target.checked })} className="accent-primary" />
          自签名 / IP 证书（跳过 TLS 校验）
        </label>
        {error && <p className="text-sm text-destructive">{error}</p>}
        <div className="flex justify-end gap-2 border-t pt-3">
          <Button variant="ghost" onClick={onClose}>取消</Button>
          <Button onClick={save} disabled={busy || !form.name.trim() || !form.baseUrl.trim() || !form.username.trim() || (!conn && !form.token.trim())}>
            {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : "保存并测试"}
          </Button>
        </div>
      </div>
    </Modal>
  );
}

function StorageEndpointModal({ endpoint, onClose, onSaved }: { endpoint: StorageEndpointView | null; onClose: () => void; onSaved: () => Promise<void> }) {
  const tenant = useSession((s) => s.currentTenant)!;
  const tid = tenant.tenant.id;
  const [form, setForm] = useState({
    name: endpoint?.name ?? "",
    endpoint: endpoint?.endpoint ?? "",
    accessKey: endpoint?.accessKey ?? "",
    secretKey: "",
    bucket: endpoint?.bucket ?? "transonce",
    useTls: endpoint?.useTls ?? false,
  });
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const test = async () => {
    setTesting(true);
    setError(null);
    setTestResult(null);
    try {
      const res = await api.integrations.testStorage(tid, {
        endpoint: form.endpoint, accessKey: form.accessKey,
        secretKey: form.secretKey || (endpoint ? "（沿用已存密钥）" : ""),
        bucket: form.bucket, useTls: form.useTls,
      });
      setTestResult(res.ok
        ? `连接成功${res.bucketExists ? `，桶 ${res.bucket} 已存在` : `，桶 ${res.bucket} 尚不存在（保存后激活时会自动创建）`}`
        : "连接失败");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setTesting(false);
    }
  };

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const body = {
        name: form.name, endpoint: form.endpoint, accessKey: form.accessKey,
        bucket: form.bucket, useTls: form.useTls,
      };
      if (endpoint) await api.integrations.updateStorage(tid, endpoint.id, { ...body, secretKey: form.secretKey });
      else await api.integrations.createStorage(tid, { ...body, secretKey: form.secretKey });
      await onSaved();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={endpoint ? `编辑存储端点：${endpoint.name}` : "添加 MinIO 端点"} onClose={onClose} wide>
      <div className="space-y-3">
        <div>
          <label className="text-sm font-medium">名称</label>
          <Input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="mt-1.5" placeholder="例如：公司 MinIO" />
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="text-sm font-medium">端点地址</label>
            <Input value={form.endpoint} onChange={(e) => setForm({ ...form, endpoint: e.target.value })} className="mt-1.5 font-mono" placeholder="182.92.151.228:9000" />
          </div>
          <div>
            <label className="text-sm font-medium">桶名</label>
            <Input value={form.bucket} onChange={(e) => setForm({ ...form, bucket: e.target.value })} className="mt-1.5 font-mono" placeholder="transonce" />
          </div>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="text-sm font-medium">Access Key</label>
            <Input value={form.accessKey} onChange={(e) => setForm({ ...form, accessKey: e.target.value })} className="mt-1.5 font-mono" />
          </div>
          <div>
            <label className="text-sm font-medium">Secret Key</label>
            <Input type="password" value={form.secretKey} onChange={(e) => setForm({ ...form, secretKey: e.target.value })} className="mt-1.5"
              placeholder={endpoint?.hasSecretKey ? `当前 ${endpoint.secretKeyMasked}，留空保持不变` : "加密存储，只回掩码"} />
          </div>
        </div>
        <label className="flex items-center gap-2 text-sm cursor-pointer">
          <input type="checkbox" checked={form.useTls} onChange={(e) => setForm({ ...form, useTls: e.target.checked })} className="accent-primary" />
          使用 TLS（https）
        </label>
        {testResult && <p className="text-xs text-emerald-700 dark:text-emerald-400 flex items-center gap-1"><CheckCircle2 className="w-3.5 h-3.5" /> {testResult}</p>}
        {error && <p className="text-sm text-destructive">{error}</p>}
        <div className="flex justify-between gap-2 border-t pt-3">
          <Button variant="outline" onClick={test} disabled={testing || !form.endpoint.trim() || !form.accessKey.trim()}>
            {testing ? <Loader2 className="w-4 h-4 animate-spin" /> : <RefreshCw className="w-4 h-4 mr-1.5" />} 测试连接
          </Button>
          <div className="flex gap-2">
            <Button variant="ghost" onClick={onClose}>取消</Button>
            <Button onClick={save} disabled={busy || !form.endpoint.trim() || !form.accessKey.trim() || (!endpoint && !form.secretKey.trim())}>
              {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : "保存"}
            </Button>
          </div>
        </div>
      </div>
    </Modal>
  );
}

// --- Prometheus 分节 -------------------------------------------------------

const PrometheusSection: FC<{
  summary: IntegrationsSummary | null;
  canManage: boolean;
  onAdd: () => void;
  onEdit: (e: PrometheusEndpointView) => void;
  onActivate: (e: PrometheusEndpointView) => Promise<void>;
  onRemove: (e: PrometheusEndpointView) => Promise<void>;
}> = ({ summary, canManage, onAdd, onEdit, onActivate, onRemove }) => {
  const prom = summary?.prometheus ?? null;
  const endpoints = (prom?.endpoints ?? []) as PrometheusEndpointView[];
  const activeId = prom?.activeEndpoint ?? null;
  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-sm font-semibold text-muted-foreground flex items-center gap-1.5">
            <span className="w-7 h-7 rounded-lg bg-rose-500/10 text-rose-600 flex items-center justify-center">
              <Activity className="w-4.5 h-4.5" />
            </span>
            监控（Prometheus）
          </h2>
          <p className="text-[11px] text-muted-foreground mt-1 ml-8.5">
            运维监控页的指标查询、target 巡检与告警同步只走激活端点；未配置时相关面板会提示到本页配置。
          </p>
        </div>
        {canManage && (
          <Button size="sm" variant="outline" onClick={onAdd}><Plus className="w-4 h-4 mr-1.5" /> 添加端点</Button>
        )}
      </div>
      {prom === null ? (
        <p className="text-xs text-muted-foreground">Prometheus 配置仅超级管理员可见。</p>
      ) : !endpoints.length ? (
        <EmptyState
          icon={Activity}
          title="还没有落库的 Prometheus 端点"
          description="尚未配置监控数据源——运维监控页的 PromQL 查询、target 巡检与告警同步不可用，请添加并激活端点。"
        />
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
          {endpoints.map((e) => {
            const is_active = e.id === activeId;
            return (
              <Card key={e.id} className="p-4">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="font-semibold flex items-center gap-2 truncate">
                      {e.name}
                      {is_active ? <Pill tone="green"><Zap className="w-3 h-3 mr-1 inline" />激活</Pill> : <Pill tone="gray">备用</Pill>}
                    </p>
                    <p className="text-[11px] text-muted-foreground truncate mt-0.5 font-mono">
                      {e.baseUrl}
                    </p>
                    <p className="text-[11px] text-muted-foreground mt-0.5">
                      {e.username ? `Basic Auth ${e.username} · 密码 ${e.passwordMasked ?? "未配置"}` : "匿名访问"}
                      {e.insecureTls ? " · 跳过 TLS 校验" : ""}
                    </p>
                  </div>
                  {canManage && (
                    <div className="flex gap-1 shrink-0">
                      {!is_active && (
                        <Button variant="ghost" size="sm" className="h-8 text-xs" title="设为激活端点" onClick={() => onActivate(e)}>
                          <Zap className="w-3.5 h-3.5 mr-1" /> 激活
                        </Button>
                      )}
                      <Button variant="ghost" size="icon" className="h-8 w-8" onClick={() => onEdit(e)}><Pencil className="w-4 h-4" /></Button>
                      <Button variant="ghost" size="icon" className="h-8 w-8 text-destructive" onClick={() => onRemove(e)}><Trash2 className="w-4 h-4" /></Button>
                    </div>
                  )}
                </div>
              </Card>
            );
          })}
          {!prom.configured && (
            <div className="lg:col-span-2 rounded-lg border border-amber-300/60 bg-amber-50/50 dark:bg-amber-950/20 dark:border-amber-800/50 px-3 py-2 text-xs text-amber-700 dark:text-amber-400 flex items-center gap-1.5">
              <TriangleAlert className="w-3.5 h-3.5 shrink-0" />
              当前没有激活端点——运维监控页的 Prometheus 查询与告警同步将报「未配置」，请激活上方任一端点。
            </div>
          )}
        </div>
      )}
    </section>
  );
};

function PrometheusEndpointModal({ endpoint, onClose, onSaved }: { endpoint: PrometheusEndpointView | null; onClose: () => void; onSaved: () => Promise<void> }) {
  const tenant = useSession((s) => s.currentTenant)!;
  const tid = tenant.tenant.id;
  const [form, setForm] = useState({
    name: endpoint?.name ?? "",
    baseUrl: endpoint?.baseUrl ?? "",
    username: endpoint?.username ?? "",
    password: "",
    insecureTls: endpoint?.insecureTls ?? false,
  });
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const test = async () => {
    setTesting(true);
    setError(null);
    setTestResult(null);
    try {
      // 凭证留空时带 endpointId：后端沿用落库的密文凭证测试，
      // 编辑弹窗不回显密码，绝不能把「沿用已存密码」占位串当真密码发出去。
      const body: { baseUrl: string; username?: string; password?: string; insecureTls?: boolean; endpointId?: string } = {
        baseUrl: form.baseUrl,
        username: form.username,
        insecureTls: form.insecureTls,
      };
      if (form.password.trim()) body.password = form.password.trim();
      if (endpoint && !body.password) body.endpointId = endpoint.id;
      const res = await api.integrations.testPrometheus(tid, body);
      setTestResult(
        res.reachable
          ? `连接成功${res.version && res.version !== "unknown" ? `，版本 ${res.version}` : ""}`
          : "连接失败",
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setTesting(false);
    }
  };

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const body = {
        name: form.name, baseUrl: form.baseUrl, username: form.username,
        insecureTls: form.insecureTls,
      };
      if (endpoint) await api.integrations.updatePrometheus(tid, endpoint.id, { ...body, password: form.password });
      else await api.integrations.createPrometheus(tid, { ...body, password: form.password });
      await onSaved();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={endpoint ? `编辑 Prometheus 端点：${endpoint.name}` : "添加 Prometheus 端点"} onClose={onClose} wide>
      <div className="space-y-3">
        <div>
          <label className="text-sm font-medium">名称</label>
          <Input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="mt-1.5" placeholder="例如：公司 Prometheus" />
        </div>
        <div>
          <label className="text-sm font-medium">Prometheus 地址</label>
          <Input value={form.baseUrl} onChange={(e) => setForm({ ...form, baseUrl: e.target.value })} className="mt-1.5 font-mono" placeholder="http://182.92.151.228:9090" />
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="text-sm font-medium">用户名 <span className="text-muted-foreground font-normal">（可选，Basic Auth）</span></label>
            <Input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} className="mt-1.5 font-mono" />
          </div>
          <div>
            <label className="text-sm font-medium">密码</label>
            <Input type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} className="mt-1.5"
              placeholder={endpoint?.hasPassword ? `当前 ${endpoint.passwordMasked}，留空保持不变` : "无认证可留空；加密存储，只回掩码"} />
          </div>
        </div>
        <label className="flex items-center gap-2 text-sm cursor-pointer">
          <input type="checkbox" checked={form.insecureTls} onChange={(e) => setForm({ ...form, insecureTls: e.target.checked })} className="accent-primary" />
          自签名 / IP 证书（跳过 TLS 校验）
        </label>
        {testResult && <p className="text-xs text-emerald-700 dark:text-emerald-400 flex items-center gap-1"><CheckCircle2 className="w-3.5 h-3.5" /> {testResult}</p>}
        {error && <p className="text-sm text-destructive">{error}</p>}
        <div className="flex justify-between gap-2 border-t pt-3">
          <Button variant="outline" onClick={test} disabled={testing || !form.baseUrl.trim()}>
            {testing ? <Loader2 className="w-4 h-4 animate-spin" /> : <RefreshCw className="w-4 h-4 mr-1.5" />} 测试连接
          </Button>
          <div className="flex gap-2">
            <Button variant="ghost" onClick={onClose}>取消</Button>
            <Button onClick={save} disabled={busy || !form.baseUrl.trim()}>
              {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : "保存"}
            </Button>
          </div>
        </div>
      </div>
    </Modal>
  );
}

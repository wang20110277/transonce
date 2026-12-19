import { useEffect, useState } from "react";
import {
  Activity, Plus, RefreshCw, Loader2, CheckCircle2, XCircle, Clock,
  ExternalLink, Trash2, ShieldAlert, ArrowRight, Play, Pencil,
  Search, Gauge, Download,
} from "lucide-react";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { PageHeader, EmptyState, StatCard, Select, timeAgo, StatusPill, Pill } from "../components/common";
import { Modal } from "../components/TeamSelect";
import { api } from "../services/api";
import { can, useSession } from "../lib/session";
import { askAgent, refreshWorkspace, useWorkspace } from "../lib/store";
import type { Monitor, PromSample, PromSeries, PromTarget } from "../types";

export function Monitoring({ onNavigate }: { onNavigate: (v: string) => void }) {
  const tenant = useSession((s) => s.currentTenant)!;
  const tid = tenant.tenant.id;
  const monitors = useWorkspace((s) => s.monitors);
  const environments = useWorkspace((s) => s.environments);
  const alerts = useWorkspace((s) => s.alerts);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<Monitor | null>(null);
  const [creating, setCreating] = useState(false);
  const [reloading, setReloading] = useState(false);
  const manage = can("monitor.manage");
  const openAlerts = alerts.filter((a) => a.status === "open");

  // 进入页面拉一次最新数据：工作区快照只在启动/切租户时加载，服务端
  // 数据变化（别的窗口删了监控、冒烟清理、Agent 建监控）不进快照，
  // 每次进入页面强制刷新一次，避免展示过期的监控/告警列表。
  useEffect(() => {
    setReloading(true);
    refreshWorkspace().finally(() => setReloading(false));
  }, [tid]);

  const reload = async () => {
    setReloading(true);
    try {
      await refreshWorkspace();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setReloading(false);
    }
  };

  const check = async (id?: string) => {
    setBusy(id ?? "all");
    setError(null);
    try {
      if (id) await api.monitors.check(tid, id);
      else await api.monitors.checkAll(tid);
      await refreshWorkspace();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const up = monitors.filter((m) => m.status === "up").length;
  const down = monitors.filter((m) => m.status === "down").length;

  return (
    <div className="space-y-5">
      <PageHeader
        title="运维监控"
        description="对部署后的服务执行健康检查；连续失败会生成告警并进入告警中心。"
        actions={
          <>
            <Button variant="outline" size="sm" onClick={reload} disabled={reloading}>
              {reloading ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : <RefreshCw className="w-4 h-4 mr-2" />} 刷新
            </Button>
            <Button variant="outline" size="sm" onClick={() => check()} disabled={!!busy}>
              {busy === "all" ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : <Play className="w-4 h-4 mr-2" />} 全部检查
            </Button>
            {manage && <Button size="sm" onClick={() => setCreating(true)}><Plus className="w-4 h-4 mr-2" /> 新建监控</Button>}
          </>
        }
      />

      {error && <div className="text-sm text-destructive bg-destructive/10 rounded-lg px-4 py-2">{error}</div>}

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <StatCard icon={Activity} label="监控项" value={monitors.length} tone="blue" />
        <StatCard icon={CheckCircle2} label="正常" value={up} tone="emerald" />
        <StatCard icon={XCircle} label="异常" value={down} tone={down ? "rose" : "default"} />
        <StatCard icon={ShieldAlert} label="未处理告警" value={openAlerts.length} tone={openAlerts.length ? "amber" : "default"} onClick={() => onNavigate("alerts")} />
      </div>

      {openAlerts.length > 0 && (
        <Card className="p-4 border-amber-300/60 bg-amber-50/50 dark:bg-amber-950/20 flex flex-wrap items-center gap-3">
          <ShieldAlert className="w-5 h-5 text-amber-600" />
          <p className="text-sm flex-1">{openAlerts.length} 条未处理告警需要关注，最早一条来自 {timeAgo(openAlerts[openAlerts.length - 1]?.createdAt)}。</p>
          <Button size="sm" variant="outline" onClick={() => onNavigate("alerts")}>查看告警 <ArrowRight className="w-3.5 h-3.5 ml-1" /></Button>
        </Card>
      )}

      {!monitors.length ? (
        <EmptyState icon={Activity} title="还没有监控项" description={manage ? "为环境或服务创建健康检查，部署后自动守护可用性。" : "请联系管理员创建监控项。"} action={
          manage ? <Button size="sm" className="mt-2" onClick={() => setCreating(true)}><Plus className="w-4 h-4 mr-2" /> 新建监控</Button> : undefined
        } />
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
          {monitors.map((m) => (
            <Card key={m.id} className="p-5">
              <div className="flex items-start justify-between gap-3">
                <div className="flex gap-3">
                  <div className={`w-10 h-10 rounded-xl flex items-center justify-center ${m.status === "up" ? "bg-emerald-500/10 text-emerald-600" : m.status === "down" ? "bg-rose-500/10 text-rose-600" : "bg-muted text-muted-foreground"}`}>
                    {m.status === "up" ? <CheckCircle2 className="w-5 h-5" /> : m.status === "down" ? <XCircle className="w-5 h-5" /> : <Clock className="w-5 h-5" />}
                  </div>
                  <div>
                    <p className="font-semibold flex items-center gap-2">{m.name} <StatusPill status={m.status} /></p>
                    <p className="text-[11px] text-muted-foreground mt-1">{m.environmentName ?? "未关联环境"} · 每 {Math.round(m.intervalSeconds / 60)} 分钟</p>
                  </div>
                </div>
                <div className="flex gap-1">
                  <Button variant="outline" size="sm" className="h-7 text-xs" disabled={busy === m.id} onClick={() => check(m.id)}>
                    {busy === m.id ? <Loader2 className="w-3 h-3 animate-spin" /> : <RefreshCw className="w-3 h-3" />}
                  </Button>
                  {manage && <Button variant="ghost" size="icon" className="h-7 w-7" onClick={() => setEditing(m)}><Pencil className="w-3.5 h-3.5" /></Button>}
                  {manage && <Button variant="ghost" size="icon" className="h-7 w-7 text-destructive" onClick={async () => {
                    if (!confirm(`删除监控「${m.name}」？`)) return;
                    await api.monitors.remove(tid, m.id);
                    await refreshWorkspace();
                  }}><Trash2 className="w-3.5 h-3.5" /></Button>}
                </div>
              </div>

              <div className="mt-4 grid grid-cols-3 gap-2 text-center">
                <div className="rounded-lg bg-muted/40 p-2">
                  <p className="text-[10px] text-muted-foreground">最近延迟</p>
                  <p className="text-sm font-semibold">{m.lastLatencyMs != null ? `${m.lastLatencyMs} ms` : "—"}</p>
                </div>
                <div className="rounded-lg bg-muted/40 p-2">
                  <p className="text-[10px] text-muted-foreground">期望状态</p>
                  <p className="text-sm font-semibold">{m.expectedStatus}</p>
                </div>
                <div className="rounded-lg bg-muted/40 p-2">
                  <p className="text-[10px] text-muted-foreground">最近检查</p>
                  <p className="text-sm font-semibold">{timeAgo(m.lastCheckedAt)}</p>
                </div>
              </div>

              <div className="mt-3 flex items-center gap-2 text-xs">
                <span className="font-mono text-muted-foreground truncate">{m.method} {m.url}</span>
                <a href={m.url} target="_blank" rel="noreferrer" className="text-primary ml-auto shrink-0"><ExternalLink className="w-3.5 h-3.5" /></a>
              </div>
              {m.lastError && <p className="mt-2 text-xs text-rose-600 bg-rose-50 dark:bg-rose-950/20 rounded px-2 py-1">{m.lastError}</p>}
            </Card>
          ))}
        </div>
      )}

      {/* Prometheus 数据源面板（集成页激活端点；未配置时提示引导）。 */}
      <PrometheusPanel onNavigate={onNavigate} />

      <div className="flex justify-end">
        <Button variant="ghost" size="sm" onClick={() => askAgent("根据当前监控与告警状态，给出运维巡检结论和处置建议")}>
          <Activity className="w-4 h-4 mr-2" /> 让 Agent 巡检
        </Button>
      </div>

      {(creating || editing) && (
        <MonitorModal monitor={editing} environments={environments} onClose={() => { setCreating(false); setEditing(null); }} onSaved={async () => { setCreating(false); setEditing(null); await refreshWorkspace(); }} />
      )}
    </div>
  );
}

// --- Prometheus 数据源面板 ---------------------------------------------------

/** PromQL 查询 + target 巡检 + 告警同步。数据源是集成配置页的激活端点，
 * 未配置 / 不可达时显示引导提示而非报错整页。 */
function PrometheusPanel({ onNavigate }: { onNavigate: (v: string) => void }) {
  const tenant = useSession((s) => s.currentTenant)!;
  const tid = tenant.tenant.id;
  const [query, setQuery] = useState("up");
  const [range, setRange] = useState("1h");
  const [queryResult, setQueryResult] = useState<PromSample[] | null>(null);
  const [series, setSeries] = useState<PromSeries[] | null>(null);
  const [targets, setTargets] = useState<PromTarget[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const promConfigured = queryResult !== null || series !== null || targets !== null || error !== null || notice !== null;

  const runQuery = async () => {
    setBusy("query");
    setError(null);
    setNotice(null);
    try {
      const end = Math.floor(Date.now() / 1000);
      const hours = Number(range.replace(/[^0-9.]/g, "")) || 1;
      const start = end - hours * 3600;
      const [instant, rng] = await Promise.all([
        api.prometheus.query(tid, query),
        api.prometheus.queryRange(tid, query, start, end, "60s"),
      ]);
      setQueryResult(instant.result);
      setSeries(rng.result);
    } catch (e) {
      setQueryResult(null);
      setSeries(null);
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const loadTargets = async () => {
    setBusy("targets");
    setError(null);
    try {
      const res = await api.prometheus.targets(tid);
      setTargets(res.items);
    } catch (e) {
      setTargets(null);
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const syncAlerts = async () => {
    setBusy("sync");
    setError(null);
    setNotice(null);
    try {
      const res = await api.prometheus.syncAlerts(tid);
      setNotice(
        `同步完成：拉取 ${res.synced} 条活跃告警，新建 ${res.created} 条，合并 ${res.merged} 条（详见告警中心）。`,
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const labelText = (metric: Record<string, string>) => {
    const parts = Object.entries(metric)
      .filter(([k]) => k !== "__name__")
      .slice(0, 3)
      .map(([k, v]) => `${k}="${v}"`);
    return parts.length ? parts.join(" ") : "—";
  };

  return (
    <Card className="p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex gap-3">
          <div className="w-10 h-10 rounded-xl bg-rose-500/10 text-rose-600 flex items-center justify-center">
            <Gauge className="w-5 h-5" />
          </div>
          <div>
            <h3 className="font-semibold">Prometheus 指标查询</h3>
            <p className="text-[11px] text-muted-foreground mt-1">
              查询走「集成配置」页激活的端点；告警同步把 firing/pending 告警落进告警中心。
            </p>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" className="h-7 text-xs" onClick={loadTargets} disabled={busy === "targets"}>
            {busy === "targets" ? <Loader2 className="w-3 h-3" /> : <RefreshCw className="w-3 h-3 mr-1" />} target 巡检
          </Button>
          <Button size="sm" className="h-7 text-xs" onClick={syncAlerts} disabled={busy === "sync"}>
            {busy === "sync" ? <Loader2 className="w-3 h-3" /> : <Download className="w-3 h-3 mr-1" />} 同步告警
          </Button>
        </div>
      </div>

      <div className="mt-4 flex flex-wrap gap-2">
        <div className="relative flex-1 min-w-[240px]">
          <Search className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && runQuery()}
            className="pl-9 font-mono text-xs"
            placeholder="PromQL 表达式，例如 up 或 node_memory_MemAvailable_bytes"
          />
        </div>
        <Select value={range} onChange={setRange} className="text-xs h-9">
          <option value="1h">近 1 小时</option>
          <option value="6h">近 6 小时</option>
          <option value="24h">近 24 小时</option>
        </Select>
        <Button size="sm" onClick={runQuery} disabled={busy === "query" || !query.trim()}>
          {busy === "query" ? <Loader2 className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />} 查询
        </Button>
      </div>

      {error && (
        <p className="mt-3 text-xs text-rose-600 bg-rose-50 dark:bg-rose-950/20 rounded px-2 py-1.5 flex items-start gap-1.5">
          <ShieldAlert className="w-3.5 h-3.5 shrink-0 mt-0.5" />
          <span className="break-all">
            {error}
            {!promConfigured || error.includes("集成配置") ? "（可到「集成配置」页添加并激活 Prometheus 端点）" : ""}
          </span>
        </p>
      )}
      {notice && (
        <p className="mt-3 text-xs text-emerald-700 dark:text-emerald-400 bg-emerald-50 dark:bg-emerald-950/20 rounded px-2 py-1.5 flex items-center gap-1.5">
          <CheckCircle2 className="w-3.5 h-3.5 shrink-0" />
          {notice}
          <button className="text-primary hover:underline ml-1 shrink-0" onClick={() => onNavigate("alerts")}>查看告警</button>
        </p>
      )}

      {/* 趋势图（纯 SVG 折线，零依赖）：一条序列一条线，值域自动归一。 */}
      {series && series.length > 0 && (
        <div className="mt-4 space-y-3">
          {series.slice(0, 3).map((s, i) => {
            const points = s.points.filter((p) => p.value !== null);
            if (points.length < 2) return null;
            const values = points.map((p) => p.value as number);
            const min = Math.min(...values);
            const max = Math.max(...values);
            const span = max - min || 1;
            const path = points
              .map((p, idx) => {
                const x = (idx / (points.length - 1)) * 100;
                const y = 28 - (((p.value as number) - min) / span) * 24;
                return `${idx === 0 ? "M" : "L"}${x.toFixed(2)} ${y.toFixed(2)}`;
              })
              .join(" ");
            return (
              <div key={i}>
                <p className="text-[10px] text-muted-foreground font-mono mb-1 truncate">
                  {s.metric.__name__ ?? query} {labelText(s.metric)} · min {min} / max {max}
                </p>
                <svg viewBox="0 0 100 30" preserveAspectRatio="none" className="w-full h-10 text-primary">
                  <path d={path} fill="none" stroke="currentColor" strokeWidth={0.8} vectorEffect="non-scaling-stroke" />
                </svg>
              </div>
            );
          })}
        </div>
      )}
      {series && series.length === 0 && (
        <p className="mt-3 text-xs text-muted-foreground">范围查询没有返回序列（窗口内无数据点）。</p>
      )}

      {/* 即时查询结果表 */}
      {queryResult && queryResult.length > 0 && (
        <div className="mt-4 rounded-lg border divide-y max-h-56 overflow-auto">
          {queryResult.map((s, i) => (
            <div key={i} className="flex items-center gap-2 px-3 py-1.5 text-[11px]">
              <span className="font-mono text-muted-foreground truncate flex-1">
                {s.metric.__name__ ?? query} {labelText(s.metric)}
              </span>
              <Pill tone={s.value !== null && s.value > 0 ? "green" : "gray"}>
                {s.value !== null ? s.value : "—"}
              </Pill>
            </div>
          ))}
        </div>
      )}
      {queryResult && queryResult.length === 0 && (
        <p className="mt-3 text-xs text-muted-foreground">即时查询没有返回样本（指标不存在或窗口内无数据）。</p>
      )}

      {/* target 巡检表 */}
      {targets && (
        <div className="mt-4">
          <div className="flex items-center justify-between mb-1.5">
            <h4 className="text-xs font-semibold text-muted-foreground">抓取目标（{targets.length}）</h4>
            <span className="text-[10px] text-muted-foreground">
              {targets.filter((t) => t.health === "up").length} 正常 · {targets.filter((t) => t.health !== "up").length} 异常
            </span>
          </div>
          {targets.length ? (
            <div className="rounded-lg border divide-y max-h-56 overflow-auto">
              {targets.map((t, i) => (
                <div key={i} className="px-3 py-1.5 text-[11px]">
                  <div className="flex items-center gap-2">
                    <StatusPill status={t.health === "up" ? "up" : t.health === "down" ? "down" : "unknown"} />
                    <span className="font-mono text-muted-foreground truncate">{t.scrapeUrl ?? "—"}</span>
                  </div>
                  {t.lastError && (
                    <p className="text-rose-600 mt-0.5 truncate" title={t.lastError}>{t.lastError}</p>
                  )}
                </div>
              ))}
            </div>
          ) : (
            <p className="text-xs text-muted-foreground">Prometheus 没有配置抓取目标。</p>
          )}
        </div>
      )}
    </Card>
  );
}

function MonitorModal({ monitor, environments, onClose, onSaved }: {
  monitor: Monitor | null;
  environments: { id: string; name: string; baseUrl?: string | null }[];
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const tenant = useSession((s) => s.currentTenant)!;
  const [form, setForm] = useState({
    name: monitor?.name ?? "",
    environmentId: monitor?.environmentId ?? "",
    url: monitor?.url ?? "",
    method: monitor?.method ?? "GET",
    expectedStatus: String(monitor?.expectedStatus ?? 200),
    intervalSeconds: String(monitor?.intervalSeconds ?? 300),
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const body = {
        name: form.name,
        environmentId: form.environmentId || undefined,
        url: form.url,
        method: form.method,
        expectedStatus: Number(form.expectedStatus) || 200,
        intervalSeconds: Number(form.intervalSeconds) || 300,
      };
      if (monitor) await api.monitors.update(tenant.tenant.id, monitor.id, body);
      else await api.monitors.create(tenant.tenant.id, body);
      await onSaved();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={monitor ? "编辑监控" : "新建监控"} onClose={onClose}>
      <div className="space-y-3">
        <div>
          <label className="text-sm font-medium">名称</label>
          <Input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="mt-1.5" placeholder="例如：生产首页健康检查" />
        </div>
        <div>
          <label className="text-sm font-medium">关联环境</label>
          <Select value={form.environmentId} onChange={(v) => {
            const env = environments.find((e) => e.id === v);
            setForm({ ...form, environmentId: v, url: form.url || env?.baseUrl || "" });
          }} className="mt-1.5 w-full">
            <option value="">不关联</option>
            {environments.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}
          </Select>
        </div>
        <div>
          <label className="text-sm font-medium">健康检查 URL</label>
          <Input value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} className="mt-1.5" placeholder="https://app.example.com/health" />
        </div>
        <div className="grid grid-cols-3 gap-3">
          <div>
            <label className="text-sm font-medium">方法</label>
            <Select value={form.method} onChange={(v) => setForm({ ...form, method: v })} className="mt-1.5 w-full">
              <option value="GET">GET</option>
              <option value="HEAD">HEAD</option>
            </Select>
          </div>
          <div>
            <label className="text-sm font-medium">期望状态</label>
            <Input value={form.expectedStatus} onChange={(e) => setForm({ ...form, expectedStatus: e.target.value })} className="mt-1.5" />
          </div>
          <div>
            <label className="text-sm font-medium">间隔（秒）</label>
            <Input value={form.intervalSeconds} onChange={(e) => setForm({ ...form, intervalSeconds: e.target.value })} className="mt-1.5" />
          </div>
        </div>
        {error && <p className="text-sm text-destructive">{error}</p>}
        <div className="flex justify-end gap-2 border-t pt-3">
          <Button variant="ghost" onClick={onClose}>取消</Button>
          <Button onClick={save} disabled={busy || !form.name.trim() || !form.url.trim()}>{busy ? <Loader2 className="w-4 h-4 animate-spin" /> : "保存"}</Button>
        </div>
      </div>
    </Modal>
  );
}

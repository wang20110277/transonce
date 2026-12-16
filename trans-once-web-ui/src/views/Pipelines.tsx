import { useEffect, useRef, useState, type FC } from "react";
import {
  Workflow, Play, Plus, Trash2, Loader2, ChevronDown, ChevronRight,
  CheckCircle2, XCircle, Clock, RefreshCw, Terminal, Package, Server, Link2, Unlink,
} from "lucide-react";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { PageHeader, EmptyState, StatusPill, Pill, Select, Textarea, formatDate, statusLabel } from "../components/common";
import { Modal } from "../components/TeamSelect";
import { api } from "../services/api";
import { can, useSession } from "../lib/session";
import { askAgent, refreshWorkspace, useWorkspace } from "../lib/store";
import type { Artifact, JenkinsConnection, JenkinsJob, Pipeline } from "../types";

export function Pipelines() {
  const tenant = useSession((s) => s.currentTenant)!;
  const pipelines = useWorkspace((s) => s.pipelines);
  const runs = useWorkspace((s) => s.pipelineRuns);
  const artifacts = useWorkspace((s) => s.artifacts);
  const jenkinsConnections = useWorkspace((s) => s.jenkinsConnections);
  const [createOpen, setCreateOpen] = useState(false);
  const [runTarget, setRunTarget] = useState<Pipeline | null>(null);
  const [bindTarget, setBindTarget] = useState<Pipeline | null>(null);
  const [expanded, setExpanded] = useState<string | null>(runs[0]?.id ?? null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const tid = tenant.tenant.id;
  const manage = can("ci.manage");
  // 激活的 Jenkins 连接是绑定/运行的默认目标（集成配置页切换）。
  const activeJenkins = jenkinsConnections.find((c) => c.isActive) ?? jenkinsConnections[0];

  // Jenkins run 在 running 状态时轮询同步（有 run 同步端点 + 页面开着才轮询）。
  const hasRunningJenkins = runs.some((r) => r.status === "running");
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  useEffect(() => {
    if (!hasRunningJenkins) {
      if (timerRef.current) { clearInterval(timerRef.current); timerRef.current = null; }
      return;
    }
    timerRef.current = setInterval(() => {
      for (const p of pipelines) {
        const running = runs.find((r) => r.pipelineId === p.id && r.status === "running");
        if (!running || !running.jenkinsBuildNumber) continue;
        api.pipelines.runSync(tid, p.id).then(refreshWorkspace).catch(() => {});
      }
    }, 10000);
    return () => { if (timerRef.current) clearInterval(timerRef.current); };
  }, [hasRunningJenkins, tid, pipelines, runs]);

  const run = async (pid: string, artifactId?: string) => {
    setBusy(pid);
    setError(null);
    setNotice(null);
    try {
      const r = await api.pipelines.run(tid, pid, artifactId);
      setExpanded(r.id);
      setRunTarget(null);
      await refreshWorkspace();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const syncRun = async (pid: string) => {
    setBusy(pid);
    setError(null);
    try {
      await api.pipelines.runSync(tid, pid);
      await refreshWorkspace();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-5">
      <PageHeader
        title="持续集成"
        description="流水线由 Agent 按需求生成，也可以手工维护；可绑定 Jenkins 任务把构建交给真实 CI 执行并跟踪结果。"
        actions={
          <>
            <Button variant="outline" size="sm" onClick={() => refreshWorkspace()}><RefreshCw className="w-4 h-4 mr-2" /> 刷新</Button>
            {manage && <Button size="sm" variant="outline" onClick={() => setCreateOpen(true)}><Server className="w-4 h-4 mr-2" /> 新建流水线</Button>}
          </>
        }
      />

      {error && <div className="text-sm text-destructive bg-destructive/10 rounded-lg px-4 py-2">{error}</div>}
      {notice && <div className="text-sm text-emerald-700 dark:text-emerald-400 bg-emerald-500/10 rounded-lg px-4 py-2">{notice}</div>}

      {/* Jenkins 连接状态条（管理入口在集成配置页；绑定默认走激活连接） */}
      {activeJenkins ? (
        <div className="rounded-lg border bg-card px-4 py-3 flex flex-wrap items-center gap-x-3 gap-y-1.5">
          <Server className="w-4 h-4 text-blue-600 shrink-0" />
          <span className="text-sm font-medium">{activeJenkins.name}</span>
          {activeJenkins.status === "error" ? (
            <Pill tone="rose">连接异常</Pill>
          ) : (
            <Pill tone="green">激活中</Pill>
          )}
          <span className="text-xs text-muted-foreground">
            {activeJenkins.baseUrl}{activeJenkins.account ? ` · 账号 ${activeJenkins.account}` : ""} · {activeJenkins.boundPipelines ?? 0} 条流水线绑定
          </span>
          {activeJenkins.status === "error" && activeJenkins.lastError && (
            <span className="text-[11px] text-destructive truncate max-w-[240px]" title={activeJenkins.lastError}>{activeJenkins.lastError}</span>
          )}
          <span className="ml-auto text-[11px] text-muted-foreground">
            {jenkinsConnections.length > 1 ? `另有 ${jenkinsConnections.length - 1} 条备用连接 · 在「集成配置」切换` : "在「集成配置」管理"}
          </span>
        </div>
      ) : (
        <div className="rounded-lg border border-dashed px-4 py-3 flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
          <Server className="w-4 h-4" />
          <span>还没有关联 Jenkins——在「配置 → 集成配置」关联并激活后，流水线即可绑定真实 CI 任务（否则为模拟执行）。</span>
        </div>
      )}

      {/* 流水线列表 */}
      <section className="space-y-2">
        <h2 className="text-sm font-semibold text-muted-foreground">流水线</h2>
        {!pipelines.length ? (
          <EmptyState icon={Workflow} title="还没有流水线" description="在需求的「一键研发闭环」中 Agent 会自动生成流水线，或点击右上角手工创建。" action={
            <Button size="sm" className="mt-2" onClick={() => setCreateOpen(true)}><Plus className="w-4 h-4 mr-2" /> 新建流水线</Button>
          } />
        ) : (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
            {pipelines.map((p) => {
              const conn = jenkinsConnections.find((c) => c.id === p.jenkinsConnectionId);
              const running = runs.find((r) => r.pipelineId === p.id && r.status === "running");
              return (
                <Card key={p.id} className="p-4">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <p className="font-semibold text-sm flex items-center gap-2">
                        <Workflow className="w-4 h-4 text-primary" /> {p.name}
                        {p.jenkinsJob ? (
                          <span title={`${conn?.name ?? "Jenkins"} · ${p.jenkinsJob}`}>
                            <Pill tone="green">
                              <Link2 className="w-3 h-3 mr-1 inline" />{p.jenkinsJob}
                            </Pill>
                          </span>
                        ) : (
                          <Pill tone="amber">模拟</Pill>
                        )}
                      </p>
                      <p className="text-xs text-muted-foreground mt-1">{p.description || "暂无描述"} · {p.trigger === "manual" ? "手动触发" : p.trigger}</p>
                    </div>
                    <div className="flex gap-1">
                      <Button size="sm" className="h-7 text-xs" onClick={() => setRunTarget(p)} disabled={busy === p.id}>
                        {busy === p.id || running ? <Loader2 className="w-3 h-3 animate-spin" /> : <><Play className="w-3 h-3 mr-1" /> 运行</>}
                      </Button>
                      {manage && (
                        <Button variant="ghost" size="sm" className="h-7 text-xs" onClick={() => setBindTarget(p)} title="绑定 Jenkins 任务">
                          <Link2 className="w-3.5 h-3.5" />
                        </Button>
                      )}
                      <Button variant="ghost" size="icon" className="h-7 w-7 text-destructive" onClick={async () => {
                        if (!confirm(`删除流水线「${p.name}」？`)) return;
                        await api.pipelines.remove(tid, p.id);
                        await refreshWorkspace();
                      }}><Trash2 className="w-3.5 h-3.5" /></Button>
                    </div>
                  </div>
                  {!p.jenkinsJob && (
                    <div className="flex flex-wrap gap-1.5 mt-3">
                      {p.stages.map((s, i) => (
                        <Pill key={i} tone="gray"><span className="text-muted-foreground">{i + 1}.</span> {s.name}</Pill>
                      ))}
                    </div>
                  )}
                  {running && (
                    <div className="mt-3 flex items-center gap-2 text-xs text-muted-foreground">
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      {running.jenkinsBuildNumber ? `Jenkins 构建 #${running.jenkinsBuildNumber} 进行中` : "运行中"}
                      {running.jenkinsBuildNumber && (
                        <Button variant="ghost" size="sm" className="h-6 text-[11px] px-2" disabled={busy === p.id} onClick={() => syncRun(p.id)}>
                          <RefreshCw className="w-3 h-3 mr-1" /> 同步状态
                        </Button>
                      )}
                    </div>
                  )}
                </Card>
              );
            })}
          </div>
        )}
      </section>

      <Card className="p-0 overflow-hidden">
        <div className="p-4 border-b bg-muted/30 flex items-center justify-between">
          <h3 className="text-sm font-semibold flex items-center gap-2"><Terminal className="w-4 h-4" /> 运行历史</h3>
          <span className="text-xs text-muted-foreground">{runs.length} 次</span>
        </div>
        <div className="divide-y">
          {runs.map((r) => {
            const pipeline = pipelines.find((p) => p.id === r.pipelineId);
            const artifact = artifacts.find((a) => a.id === r.artifactId);
            const open = expanded === r.id;
            return (
              <div key={r.id}>
                <button className="w-full text-left p-4 flex flex-wrap items-center gap-3 hover:bg-muted/30" onClick={() => setExpanded(open ? null : r.id)}>
                  {open ? <ChevronDown className="w-4 h-4 text-muted-foreground" /> : <ChevronRight className="w-4 h-4 text-muted-foreground" />}
                  <div className={`w-8 h-8 rounded-full flex items-center justify-center ${r.status === "succeeded" ? "bg-emerald-500/10 text-emerald-600" : r.status === "failed" ? "bg-rose-500/10 text-rose-600" : "bg-blue-500/10 text-blue-600"}`}>
                    {r.status === "succeeded" ? <CheckCircle2 className="w-4 h-4" /> : r.status === "failed" ? <XCircle className="w-4 h-4" /> : <Loader2 className="w-4 h-4 animate-spin" />}
                  </div>
                  <div className="flex-1 min-w-[180px]">
                    <p className="text-sm font-medium">{pipeline?.name ?? "流水线已删除"}</p>
                    <p className="text-[11px] text-muted-foreground mt-0.5">
                      {formatDate(r.startedAt)}{artifact ? ` · 制品 ${artifact.name} ${artifact.version}` : ""}
                      {r.jenkinsBuildNumber ? ` · Jenkins #${r.jenkinsBuildNumber}` : ""}
                    </p>
                  </div>
                  {r.jenkinsBuildNumber ? (
                    r.jenkinsBuildUrl ? (
                      <a href={r.jenkinsBuildUrl} target="_blank" rel="noreferrer" className="text-xs text-primary hover:underline" onClick={(e) => e.stopPropagation()}>
                        <Link2 className="w-3 h-3 mr-1 inline" />Jenkins #{r.jenkinsBuildNumber}
                      </a>
                    ) : (
                      <Pill tone="green">真实 CI</Pill>
                    )
                  ) : r.simulated && <Pill tone="amber">模拟</Pill>}
                  <StatusPill status={r.status} />
                </button>
                {open && (
                  <div className="px-4 pb-4 md:px-12 space-y-3">
                    <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-2">
                      {r.stages.map((s, i) => (
                        <div key={i} className={`rounded-lg border p-2.5 ${s.status === "success" ? "border-emerald-300/60 bg-emerald-50/40 dark:bg-emerald-950/20" : s.status === "failed" ? "border-rose-300/60" : ""}`}>
                          <div className="flex items-center gap-1.5">
                            {s.status === "success" ? <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500" /> : s.status === "failed" ? <XCircle className="w-3.5 h-3.5 text-rose-500" /> : <Clock className="w-3.5 h-3.5 text-muted-foreground" />}
                            <span className="text-xs font-medium truncate">{s.name}</span>
                          </div>
                          <p className="text-[10px] text-muted-foreground mt-1">{s.durationMs ? `${s.durationMs} ms` : statusLabel[s.status ?? ""] ?? s.status ?? "—"}</p>
                        </div>
                      ))}
                    </div>
                    {r.status === "running" && pipeline?.jenkinsJob && (
                      <div className="flex items-center gap-2">
                        <Button size="sm" variant="outline" disabled={busy === r.pipelineId} onClick={() => syncRun(r.pipelineId)}>
                          <RefreshCw className="w-3.5 h-3.5 mr-1.5" /> 同步 Jenkins 状态
                        </Button>
                        <span className="text-[11px] text-muted-foreground">手动拉取最新构建结果</span>
                      </div>
                    )}
                    {r.log && <pre className="text-[11px] font-mono bg-zinc-950 text-zinc-200 rounded-lg p-3 overflow-auto max-h-[260px] whitespace-pre-wrap">{r.log}</pre>}
                  </div>
                )}
              </div>
            );
          })}
          {!runs.length && <p className="text-sm text-muted-foreground text-center py-10">暂无运行记录</p>}
        </div>
      </Card>

      {createOpen && <PipelineModal jenkinsConnections={jenkinsConnections} onClose={() => setCreateOpen(false)} onCreated={async () => { setCreateOpen(false); await refreshWorkspace(); }} />}
      {runTarget && (
        <RunModal pipeline={runTarget} artifacts={artifacts} busy={busy === runTarget.id} onClose={() => setRunTarget(null)} onRun={(aid) => run(runTarget.id, aid)} />
      )}
      {bindTarget && (
        <BindJenkinsModal
          pipeline={bindTarget}
          connections={jenkinsConnections}
          onClose={() => setBindTarget(null)}
          onSaved={async () => { setBindTarget(null); await refreshWorkspace(); }}
        />
      )}

      <div className="flex justify-end">
        <Button variant="ghost" size="sm" onClick={() => askAgent("审视当前流水线，指出缺失的质量门禁并给出改进建议")}>
          <Package className="w-4 h-4 mr-2" /> 让 Agent 评审流水线
        </Button>
      </div>
    </div>
  );
}

// --- 绑定 Jenkins 任务 -----------------------------------------------------

function BindJenkinsModal({ pipeline, connections, onClose, onSaved }: {
  pipeline: Pipeline;
  connections: JenkinsConnection[];
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const tenant = useSession((s) => s.currentTenant)!;
  const tid = tenant.tenant.id;
  // 默认锁定激活连接：绑定语义 = 「把流水线交给当前激活的 Jenkins」。
  const active = connections.find((c) => c.isActive) ?? connections[0];
  const boundStillActive = pipeline.jenkinsConnectionId
    && connections.some((c) => c.id === pipeline.jenkinsConnectionId && c.isActive);
  const [connectionId, setConnectionId] = useState(
    boundStillActive ? pipeline.jenkinsConnectionId! : (active?.id ?? connections[0]?.id ?? "")
  );
  const [job, setJob] = useState(
    boundStillActive ? (pipeline.jenkinsJob ?? "") : ""
  );
  const [jobs, setJobs] = useState<JenkinsJob[]>([]);
  const [loadingJobs, setLoadingJobs] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!connectionId) return;
    setLoadingJobs(true);
    setError(null);
    api.jenkins.jobs(tid, connectionId)
      .then((res) => setJobs(res.jobs))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoadingJobs(false));
  }, [tid, connectionId]);

  const save = async (unbind = false) => {
    setBusy(true);
    setError(null);
    try {
      await api.jenkins.bindPipeline(tid, pipeline.id, unbind ? { connectionId: null, job: null } : { connectionId, job });
      await onSaved();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={`绑定 Jenkins 任务：${pipeline.name}`} onClose={onClose} wide>
      <div className="space-y-3">
        {!connections.length ? (
          <p className="text-sm text-muted-foreground">还没有 Jenkins 连接，请先在上方「关联 Jenkins」。</p>
        ) : (
          <>
            <div>
              <label className="text-sm font-medium">Jenkins 连接</label>
              <Select value={connectionId} onChange={(v) => { setConnectionId(v); setJob(""); }} className="mt-1.5 w-full">
                {connections.map((c) => <option key={c.id} value={c.id}>{c.name}（{c.baseUrl}）</option>)}
              </Select>
            </div>
            <div>
              <label className="text-sm font-medium">任务（Job）</label>
              {loadingJobs ? (
                <p className="text-xs text-muted-foreground mt-2 flex items-center gap-1.5"><Loader2 className="w-3.5 h-3.5 animate-spin" /> 正在拉取任务列表…</p>
              ) : jobs.length ? (
                <Select value={job} onChange={setJob} className="mt-1.5 w-full font-mono">
                  <option value="">不绑定（保持模拟执行）</option>
                  {jobs.map((j) => (
                    <option key={j.name} value={j.name}>
                      {j.name}{j.color?.includes("disabled") ? "（已禁用）" : ""}
                    </option>
                  ))}
                </Select>
              ) : (
                <p className="text-xs text-muted-foreground mt-2">该连接下没有任务，或加载失败（{error ?? "空"}）。</p>
              )}
            </div>
            <p className="text-[11px] text-muted-foreground">
              绑定后「运行」会真实触发 Jenkins 构建并跟踪结果（轮询上限约 5 分钟，超时后可点「同步状态」继续）；
              关联了制品时会把制品 ID 作为参数 <code>ARTIFACT_ID</code> 传入（参数化任务可用）。
            </p>
            {error && <p className="text-sm text-destructive">{error}</p>}
            <div className="flex justify-between gap-2 border-t pt-3">
              {pipeline.jenkinsJob ? (
                <Button variant="ghost" disabled={busy} onClick={() => save(true)}>
                  <Unlink className="w-4 h-4 mr-2" /> 解除绑定
                </Button>
              ) : <span />}
              <div className="flex gap-2">
                <Button variant="ghost" onClick={onClose}>取消</Button>
                <Button onClick={() => save(false)} disabled={busy || !job}>
                  {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : "保存绑定"}
                </Button>
              </div>
            </div>
          </>
        )}
      </div>
    </Modal>
  );
}

function RunModal({ pipeline, artifacts, busy, onClose, onRun }: {
  pipeline: Pipeline;
  artifacts: Artifact[];
  busy: boolean;
  onClose: () => void;
  onRun: (artifactId?: string) => void;
}) {
  const [artifactId, setArtifactId] = useState(artifacts[0]?.id ?? "");
  return (
    <Modal title={`运行流水线：${pipeline.name}`} onClose={onClose}>
      <div className="space-y-3">
        <div>
          <label className="text-sm font-medium">关联制品（可选）</label>
          <Select value={artifactId} onChange={setArtifactId} className="mt-1.5 w-full">
            <option value="">不关联</option>
            {artifacts.map((a) => <option key={a.id} value={a.id}>{a.name} {a.version}</option>)}
          </Select>
          <p className="text-[11px] text-muted-foreground mt-1">
            {pipeline.jenkinsJob
              ? `将真实触发 Jenkins 任务 ${pipeline.jenkinsJob}，制品 ID 作为参数传入。`
              : "未绑定 Jenkins 时，流水线会校验并记录各阶段执行结果（模拟）。"}
          </p>
        </div>
        <div className="flex justify-end gap-2 border-t pt-3">
          <Button variant="ghost" onClick={onClose}>取消</Button>
          <Button onClick={() => onRun(artifactId || undefined)} disabled={busy}>
            {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : <><Play className="w-4 h-4 mr-2" /> 开始运行</>}
          </Button>
        </div>
      </div>
    </Modal>
  );
}

function PipelineModal({ jenkinsConnections, onClose, onCreated }: { jenkinsConnections: JenkinsConnection[]; onClose: () => void; onCreated: () => Promise<void> }) {
  const tenant = useSession((s) => s.currentTenant)!;
  const [form, setForm] = useState({
    name: "",
    description: "",
    stages: "安装依赖 | npm ci\n静态检查 | npm run lint\n构建 | npm run build\n测试 | npm test",
    jenkinsConnectionId: "",
    jenkinsJob: "",
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const create = async () => {
    setBusy(true);
    setError(null);
    try {
      const stages = form.stages.split("\n").map((line) => line.trim()).filter(Boolean).map((line) => {
        const [name, command] = line.split("|").map((s) => s.trim());
        return { name: name || "步骤", command: command || "" };
      });
      await api.pipelines.create(tenant.tenant.id, {
        name: form.name, description: form.description, stages, trigger: "manual",
        jenkinsConnectionId: form.jenkinsConnectionId || undefined,
        jenkinsJob: form.jenkinsJob || undefined,
      });
      await onCreated();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title="新建流水线" onClose={onClose} wide>
      <div className="space-y-3">
        <div>
          <label className="text-sm font-medium">名称</label>
          <Input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="mt-1.5" placeholder="例如：主站构建部署流水线" />
        </div>
        <div>
          <label className="text-sm font-medium">描述</label>
          <Input value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} className="mt-1.5" />
        </div>
        <div>
          <label className="text-sm font-medium">阶段（每行：阶段名 | 命令）</label>
          <Textarea value={form.stages} onChange={(v) => setForm({ ...form, stages: v })} rows={6} className="font-mono text-xs" />
          <p className="text-[11px] text-muted-foreground mt-1">仅在未绑定 Jenkins 时作为记录性阶段展示。</p>
        </div>
        {jenkinsConnections.length > 0 && (
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="text-sm font-medium">Jenkins 连接（可选）</label>
              <Select value={form.jenkinsConnectionId} onChange={(v) => setForm({ ...form, jenkinsConnectionId: v, jenkinsJob: "" })} className="mt-1.5 w-full">
                <option value="">不绑定</option>
                {jenkinsConnections.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </Select>
            </div>
            <div>
              <label className="text-sm font-medium">任务名（可选，须填写全名）</label>
              <Input value={form.jenkinsJob} onChange={(e) => setForm({ ...form, jenkinsJob: e.target.value })} className="mt-1.5 font-mono" placeholder="例如 retail-api-build" disabled={!form.jenkinsConnectionId} />
            </div>
          </div>
        )}
        {error && <p className="text-sm text-destructive">{error}</p>}
        <div className="flex justify-end gap-2 border-t pt-3">
          <Button variant="ghost" onClick={onClose}>取消</Button>
          <Button onClick={create} disabled={busy || !form.name.trim()}>{busy ? <Loader2 className="w-4 h-4 animate-spin" /> : "创建"}</Button>
        </div>
      </div>
    </Modal>
  );
}

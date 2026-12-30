import type {
  Agent, Alert, Artifact, AuthConfig, AuthSettings, AuthUser, Conversation, Dashboard, Deployment, DevTask,
  Environment, JoinRequest, Meeting, Member, Monitor, Permission, Pipeline,
  PipelineRun, Project, Requirement, Role, System, Codebase, TenantDetail,
  TenantSummary, TestRun, AgentRun, ActivityEvent, GitlabConnection, GitRepo,
  RepoAccessRequest, RepoAccessRole, AlertChannel, AlertChannelInput, AlertDelivery,
  WorkbenchEntry, WorkbenchFile, WorkbenchGitStatus, GitCommit, DevServerStatus, GameServerStatus,
  JenkinsConnection, JenkinsJob, IntegrationsSummary, StorageEndpointView,
  TerminalSessionInfo, TerminalFrame, SshHost, SshHostInput,
  PrometheusEndpointView, PromSample, PromSeries, PromTarget, PromSyncResult,
  ProjectTypeInfo, DeviceList, MobilePreviewStatus, WorkbenchPluginState,
} from "../types";

const BASE = "/api";
const TOKEN_KEY = "transonce.token";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}
export function setToken(token: string | null) {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

let unauthorizedHandler: (() => void) | null = null;
export function onUnauthorized(fn: () => void) {
  unauthorizedHandler = fn;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(`${BASE}${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 401) {
    unauthorizedHandler?.();
  }
  if (!res.ok) {
    let msg = `${res.status}`;
    try {
      const text = await res.text();
      try {
        const parsed = JSON.parse(text);
        msg = typeof parsed.detail === "string" ? parsed.detail : JSON.stringify(parsed.detail ?? parsed);
      } catch {
        msg = text.slice(0, 400) || msg;
      }
    } catch {
      /* ignore */
    }
    throw new ApiError(res.status, msg);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

/** multipart 上传：走 XMLHttpRequest 以获得进度事件（fetch 拿不到上传进度）。 */
function upload<T>(
  path: string,
  file: globalThis.File,
  fields: Record<string, string> = {},
  onProgress?: (fraction: number) => void,
): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const form = new FormData();
    Object.entries(fields).forEach(([k, v]) => form.append(k, v));
    form.append("file", file, file.name);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${BASE}${path}`);
    const token = getToken();
    if (token) xhr.setRequestHeader("Authorization", `Bearer ${token}`);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      if (xhr.status === 401) unauthorizedHandler?.();
      let payload: unknown = null;
      try {
        payload = xhr.responseText ? JSON.parse(xhr.responseText) : null;
      } catch {
        payload = null;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(payload as T);
      } else {
        const detail =
          payload && typeof payload === "object" && "detail" in payload && typeof (payload as { detail: unknown }).detail === "string"
            ? (payload as { detail: string }).detail
            : `上传失败（${xhr.status}）`;
        reject(new ApiError(xhr.status, detail));
      }
    };
    xhr.onerror = () => reject(new ApiError(0, "网络错误，上传中断"));
    xhr.onabort = () => reject(new ApiError(0, "上传已取消"));
    xhr.send(form);
  });
}

/** 触发浏览器下载：预签名 302 由浏览器自行跟随。 */
function download(path: string): void {
  const token = getToken();
  const url = `${BASE}${path}`;
  if (!token) {
    window.open(url, "_blank", "noopener");
    return;
  }
  // 带 Authorization 的下载不能直接 window.open——先 fetch 成 blob 再存。
  fetch(url, { headers: { Authorization: `Bearer ${token}` } })
    .then(async (res) => {
      if (!res.ok) {
        let msg = `${res.status}`;
        try {
          const parsed = await res.json();
          if (typeof parsed?.detail === "string") msg = parsed.detail;
        } catch {
          /* ignore */
        }
        throw new ApiError(res.status, msg);
      }
      // 302 后 fetch 已自动跟随到预签名地址，拿到的就是对象本体。
      const blob = await res.blob();
      const cd = res.headers.get("content-disposition") ?? "";
      const match = /filename\*?=(?:UTF-8'')?([^;]+)/i.exec(cd);
      const name = match ? decodeURIComponent(match[1].replace(/["']/g, "")) : "artifact";
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 60_000);
    })
    .catch((e) => {
      unauthorizedHandler?.();
      console.error("download failed", e);
    });
}

const get = <T>(p: string) => request<T>("GET", p);
const post = <T>(p: string, b?: unknown) => request<T>("POST", p, b ?? {});
const put = <T>(p: string, b: unknown) => request<T>("PUT", p, b);
const patch = <T>(p: string, b: unknown) => request<T>("PATCH", p, b);
const del = <T>(p: string) => request<T>("DELETE", p);

const T = (tenantId: string) => `/tenants/${tenantId}`;

export const api = {
  auth: {
    login: (email: string, password: string) =>
      post<{ token: string; user: AuthUser }>("/auth/login", { email, password }),
    register: (email: string, name: string, password: string) =>
      post<{ token: string; user: AuthUser }>("/auth/register", { email, name, password }),
    ldapLogin: (username: string, password: string) =>
      post<{ token: string; user: AuthUser }>("/auth/ldap/login", { username, password }),
    me: () => get<{ user: AuthUser; memberships: TenantSummary[] }>("/auth/me"),
    updateMe: (body: Partial<{ name: string; email: string; avatar: string; password: string; currentPassword: string }>) =>
      patch<AuthUser>("/auth/me", body),
    config: () => get<AuthConfig>("/auth/config"),
    platformUsers: (q = "") =>
      get<{ items: import("../types").PlatformUser[] }>(`/auth/users${q ? `?q=${encodeURIComponent(q)}` : ""}`),
    grantSuperAdmin: (userId: string) =>
      put<{ superAdmin: import("../types").PlatformUser }>("/auth/super-admins", { userId }),
    revokeSuperAdmin: (userId: string) =>
      del<{ ok: true }>(`/auth/super-admins/${userId}`),
    authSettings: () => get<AuthSettings>("/auth/settings"),
    // clientSecret 省略 = 保留已存值；空串 = 清除；非空 = 替换。
    updateAuthSettings: (body: Partial<{
      passwordLoginEnabled: boolean;
      registrationEnabled: boolean;
      microsoft: Partial<AuthSettings["microsoft"]> & { clientSecret?: string };
      oidc: Partial<AuthSettings["oidc"]> & { clientSecret?: string };
      ldap: Partial<AuthSettings["ldap"]> & { clientSecret?: string };
    }>) => put<AuthSettings>("/auth/settings", body),
    microsoftStart: (redirectUri: string) =>
      post<{ url: string }>("/auth/microsoft/start", { redirectUri }),
    microsoftCallback: (code: string, state: string) =>
      post<{ token: string; user: AuthUser }>("/auth/microsoft/callback", { code, state }),
    oidcStart: (redirectUri: string) =>
      post<{ url: string }>("/auth/oidc/start", { redirectUri }),
    oidcCallback: (code: string, state: string) =>
      post<{ token: string; user: AuthUser }>("/auth/oidc/callback", { code, state }),
    permissions: () => get<Permission[]>("/permissions"),
  },

  tenants: {
    list: () => get<{ items: TenantSummary[] }>("/tenants"),
    discover: (q?: string) =>
      get<{ items: { tenant: TenantDetail["tenant"]; memberCount: number; myRequestStatus: string | null }[] }>(
        `/tenants/discover${q ? `?q=${encodeURIComponent(q)}` : ""}`,
      ),
    create: (body: { name: string; description?: string; joinPolicy?: string }) =>
      post<TenantSummary>("/tenants", body),
    detail: (tid: string) => get<TenantDetail>(T(tid)),
    dashboard: (tid: string) => get<Dashboard>(`${T(tid)}/dashboard`),
    activity: (tid: string, limit = 50) => get<ActivityEvent[]>(`${T(tid)}/activity?limit=${limit}`),

    roles: (tid: string) => get<Role[]>(`${T(tid)}/roles`),
    createRole: (tid: string, body: { name: string; description?: string; permissions: string[] }) =>
      post<Role>(`${T(tid)}/roles`, body),
    updateRole: (tid: string, rid: string, body: Partial<{ name: string; description: string; permissions: string[] }>) =>
      patch<Role>(`${T(tid)}/roles/${rid}`, body),
    deleteRole: (tid: string, rid: string) => del<{ ok: true }>(`${T(tid)}/roles/${rid}`),

    members: (tid: string) => get<Member[]>(`${T(tid)}/members`),
    addMember: (tid: string, body: { email: string; name?: string; roleId?: string; isTenantAdmin?: boolean }) =>
      post<Member>(`${T(tid)}/members`, body),
    updateMember: (tid: string, uid: string, body: Partial<{ roleId: string; isTenantAdmin: boolean; status: string }>) =>
      patch<Member>(`${T(tid)}/members/${uid}`, body),
    removeMember: (tid: string, uid: string) => del<{ ok: true }>(`${T(tid)}/members/${uid}`),

    joinRequests: (tid: string) => get<JoinRequest[]>(`${T(tid)}/join-requests`),
    requestJoin: (tid: string, body: { message?: string; roleId?: string }) =>
      post<JoinRequest>(`${T(tid)}/join-requests`, body),
    approveJoin: (tid: string, rid: string, roleId?: string) =>
      post<{ ok: true }>(`${T(tid)}/join-requests/${rid}/approve`, { roleId }),
    rejectJoin: (tid: string, rid: string) =>
      post<{ ok: true }>(`${T(tid)}/join-requests/${rid}/reject`),

    agents: (tid: string) => get<Agent[]>(`${T(tid)}/agents`),
    updateAgent: (tid: string, aid: string, body: Partial<Agent> & { systemPrompt?: string }) =>
      patch<Agent>(`${T(tid)}/agents/${aid}`, body),
    resetAgent: (tid: string) => post<Agent>(`${T(tid)}/agents/reset`),
  },

  projects: {
    list: (tid: string) => get<Project[]>(`${T(tid)}/projects`),
    create: (tid: string, body: { name: string; description?: string }) => post<Project>(`${T(tid)}/projects`, body),
    update: (tid: string, pid: string, body: Partial<Project>) => patch<Project>(`${T(tid)}/projects/${pid}`, body),
    remove: (tid: string, pid: string) => del<{ ok: true }>(`${T(tid)}/projects/${pid}`),
    systems: (tid: string, pid: string) => get<System[]>(`${T(tid)}/projects/${pid}/systems`),
    createSystem: (tid: string, pid: string, body: { name: string; description?: string }) =>
      post<System>(`${T(tid)}/projects/${pid}/systems`, body),
    removeSystem: (tid: string, sid: string) => del<{ ok: true }>(`${T(tid)}/systems/${sid}`),
    createCodebase: (tid: string, sid: string, body: { name?: string; repoId?: string; repoUrl?: string; language?: string; defaultBranch?: string }) =>
      post<Codebase>(`${T(tid)}/systems/${sid}/codebases`, body),
    removeCodebase: (tid: string, cid: string) => del<{ ok: true }>(`${T(tid)}/codebases/${cid}`),
  },

  meetings: {
    list: (tid: string) => get<Meeting[]>(`${T(tid)}/meetings`),
    create: (tid: string, body: Partial<Meeting> & { title: string; rawNotes: string }) =>
      post<Meeting>(`${T(tid)}/meetings`, body),
    remove: (tid: string, mid: string) => del<{ ok: true }>(`${T(tid)}/meetings/${mid}`),
    extract: (tid: string, mid: string, save = false) =>
      post<{ requirements: Requirement[]; count: number }>(`${T(tid)}/meetings/${mid}/extract?save=${save}`),
  },

  requirements: {
    list: (tid: string) => get<Requirement[]>(`${T(tid)}/requirements`),
    create: (tid: string, body: Partial<Requirement> | Partial<Requirement>[]) =>
      post<Requirement[]>(`${T(tid)}/requirements`, body),
    get: (tid: string, rid: string) => get<Requirement>(`${T(tid)}/requirements/${rid}`),
    update: (tid: string, rid: string, body: Partial<Requirement>) =>
      patch<Requirement>(`${T(tid)}/requirements/${rid}`, body),
    remove: (tid: string, rid: string) => del<{ ok: true }>(`${T(tid)}/requirements/${rid}`),
    design: (tid: string, rid: string, force = false) =>
      post<Requirement>(`${T(tid)}/requirements/${rid}/design?force=${force}`),
    breakdown: (tid: string, rid: string, force = false) =>
      post<DevTask[]>(`${T(tid)}/requirements/${rid}/breakdown?force=${force}`),
    code: (tid: string, rid: string, force = false) =>
      post<Artifact>(`${T(tid)}/requirements/${rid}/code?force=${force}`),
    test: (tid: string, rid: string, force = false) =>
      post<TestRun>(`${T(tid)}/requirements/${rid}/test?force=${force}`),
    cancel: (tid: string, rid: string) =>
      post<{ cancelled: string[] }>(`${T(tid)}/requirements/${rid}/cancel`),
    autopilot: (tid: string, rid: string, body: { environmentId?: string; deploy?: boolean } = {}) =>
      post<{ requirementId: string; steps: { stage: string; ok: boolean; detail: string }[]; artifact: Artifact; testRun: TestRun; pipelineRun: PipelineRun; deployment: Deployment | null }>(
        `${T(tid)}/requirements/${rid}/autopilot`, body,
      ),
  },

  tasks: {
    list: (tid: string) => get<DevTask[]>(`${T(tid)}/tasks`),
    updateStatus: (tid: string, taskId: string, status: string) =>
      patch<DevTask>(`${T(tid)}/tasks/${taskId}/status`, { status }),
    run: (tid: string, taskId: string) => post<DevTask>(`${T(tid)}/tasks/${taskId}/run`),
  },

  testRuns: {
    list: (tid: string) => get<TestRun[]>(`${T(tid)}/test-runs`),
  },

  agentRuns: {
    list: (tid: string, limit = 50) => get<AgentRun[]>(`${T(tid)}/agent-runs?limit=${limit}`),
  },

  artifacts: {
    list: (tid: string) => get<Artifact[]>(`${T(tid)}/artifacts`),
    get: (tid: string, aid: string) => get<Artifact>(`${T(tid)}/artifacts/${aid}`),
    remove: (tid: string, aid: string) => del<{ ok: true }>(`${T(tid)}/artifacts/${aid}`),
    release: (tid: string, aid: string, environmentId: string, notes?: string) =>
      post<Deployment>(`${T(tid)}/artifacts/${aid}/release`, { environmentId, notes }),
    // multipart 上传（对象存储）；onProgress 0..1 驱动进度条。
    upload: (tid: string, file: globalThis.File, fields?: { version?: string; requirementId?: string },
             onProgress?: (fraction: number) => void) =>
      upload<Artifact>(`${T(tid)}/artifacts/upload`, file, {
        version: fields?.version ?? "", requirementId: fields?.requirementId ?? "",
      }, onProgress),
    // 触发浏览器下载（服务端 302 到预签名 URL）。
    download: (tid: string, aid: string) => download(`${T(tid)}/artifacts/${aid}/download`),
  },

  workspace: {
    // 文件树懒加载：每次拉一层，path 为相对工作区根的目录路径。
    // root：对话工作目录（本机绝对路径，白名单锚定）；空 = 沙箱工作区。
    tree: (tid: string, path = "", root?: string) =>
      get<{ path: string; absPath?: string; entries: WorkbenchEntry[] }>(`${T(tid)}/workspace/tree?path=${encodeURIComponent(path)}${root ? `&root=${encodeURIComponent(root)}` : ""}`),
    gitStatus: (tid: string, root?: string) =>
      get<WorkbenchGitStatus>(`${T(tid)}/workspace/git-status${root ? `?root=${encodeURIComponent(root)}` : ""}`),
    gitLog: (tid: string, root?: string, limit = 50) =>
      get<GitCommit[]>(`${T(tid)}/workspace/git-log?limit=${limit}${root ? `&root=${encodeURIComponent(root)}` : ""}`),
    gitCommitDetail: (tid: string, sha: string, root?: string) =>
      get<{ files: { status: string; path: string; oldPath?: string }[] }>(`${T(tid)}/workspace/git-commit?sha=${encodeURIComponent(sha)}${root ? `&root=${encodeURIComponent(root)}` : ""}`),
    gitDiff: (tid: string, sha: string, path: string, root?: string) =>
      get<{ diff: string }>(`${T(tid)}/workspace/git-diff?sha=${encodeURIComponent(sha)}&path=${encodeURIComponent(path)}${root ? `&root=${encodeURIComponent(root)}` : ""}`),
    gitWorktreeDiff: (tid: string, path: string, staged: boolean, root?: string) =>
      get<{ diff: string }>(`${T(tid)}/workspace/git-worktree-diff?path=${encodeURIComponent(path)}&staged=${staged}${root ? `&root=${encodeURIComponent(root)}` : ""}`),
    gitRangeDiff: (tid: string, shaA: string, shaB: string, root?: string, path?: string) =>
      get<{ diff: string; a: string; b: string }>(`${T(tid)}/workspace/git-range-diff?shaA=${encodeURIComponent(shaA)}&shaB=${encodeURIComponent(shaB)}${path ? `&path=${encodeURIComponent(path)}` : ""}${root ? `&root=${encodeURIComponent(root)}` : ""}`),
    gitFileLog: (tid: string, path: string, root?: string, limit = 50) =>
      get<GitCommit[]>(`${T(tid)}/workspace/git-file-log?path=${encodeURIComponent(path)}&limit=${limit}${root ? `&root=${encodeURIComponent(root)}` : ""}`),
    gitBranches: (tid: string, root?: string) =>
      get<{ current: string | null; branches: string[] }>(`${T(tid)}/workspace/git-branches${root ? `?root=${encodeURIComponent(root)}` : ""}`),
    gitBranchCreate: (tid: string, name: string, root?: string, fromRef?: string) =>
      post<{ ok: true; current: string | null; branches: string[] }>(`${T(tid)}/workspace/git-branch-create`, { name, root, fromRef }),
    gitBranchCheckout: (tid: string, name: string, root?: string) =>
      post<WorkbenchGitStatus & { ok: true; current: string | null; branches: string[] }>(`${T(tid)}/workspace/git-branch-checkout`, { name, root }),
    gitBranchDelete: (tid: string, name: string, root?: string, force = false) =>
      post<{ ok: true; current: string | null; branches: string[] }>(`${T(tid)}/workspace/git-branch-delete`, { name, root, force }),
    gitReset: (tid: string, sha: string, mode: "soft" | "mixed" | "hard", root?: string) =>
      post<WorkbenchGitStatus & { ok: true }>(`${T(tid)}/workspace/git-reset`, { sha, mode, root }),
    gitDiscard: (tid: string, paths: string[], root?: string) =>
      post<WorkbenchGitStatus & { ok: true }>(`${T(tid)}/workspace/git-discard`, { paths, root }),
    gitInit: (tid: string, root?: string) =>
      post<{ initialized: boolean; already: boolean; branch: string | null }>(`${T(tid)}/workspace/git-init`, { root }),
    gitStage: (tid: string, paths: string[], root?: string) =>
      post<WorkbenchGitStatus & { ok: true }>(`${T(tid)}/workspace/git-stage`, { paths, root }),
    gitUnstage: (tid: string, paths: string[], root?: string) =>
      post<WorkbenchGitStatus & { ok: true }>(`${T(tid)}/workspace/git-unstage`, { paths, root }),
    gitCommit: (tid: string, message: string, root?: string) =>
      post<WorkbenchGitStatus & { ok: true; summary: string }>(`${T(tid)}/workspace/git-commit`, { message, root }),
    gitPush: (tid: string, root?: string) =>
      post<WorkbenchGitStatus & { ok: true; output: string }>(`${T(tid)}/workspace/git-push`, { root }),
    gitPull: (tid: string, root?: string) =>
      post<WorkbenchGitStatus & { ok: true; output: string; fastForward: boolean; changed: string[] }>(`${T(tid)}/workspace/git-pull`, { root }),
    file: (tid: string, path: string, root?: string) =>
      get<WorkbenchFile>(`${T(tid)}/workspace/file?path=${encodeURIComponent(path)}${root ? `&root=${encodeURIComponent(root)}` : ""}`),
    saveFile: (tid: string, path: string, content: string, root?: string) =>
      put<{ path: string; size: number }>(`${T(tid)}/workspace/file`, { path, content, root }),
    createEntry: (tid: string, parentPath: string, name: string, type: "file" | "dir", root?: string) =>
      post<{ ok: true }>(`${T(tid)}/workspace/entries`, { parentPath, name, type, root }),
    renameEntry: (tid: string, path: string, newName: string, root?: string) =>
      post<{ ok: true }>(`${T(tid)}/workspace/entries/rename`, { path, newName, root }),
    moveEntry: (tid: string, path: string, destDir: string, root?: string) =>
      post<{ ok: true }>(`${T(tid)}/workspace/entries/move`, { path, destDir, root }),
    removeEntry: (tid: string, path: string, root?: string) =>
      del<{ ok: true }>(`${T(tid)}/workspace/entries?path=${encodeURIComponent(path)}${root ? `&root=${encodeURIComponent(root)}` : ""}`),
    // 本地成果上传远程制品仓（目录打包 zip / 单文件直传）。
    publish: (tid: string, path: string, name?: string, requirementId?: string, root?: string) =>
      post<Artifact>(`${T(tid)}/workspace/publish`, { path, name, requirementId, root }),
    // dev server（预览真实前端项目）：启动/状态/停止/日志。
    devStart: (tid: string, root: string, command?: string) =>
      post<DevServerStatus>(`${T(tid)}/workspace/dev/start`, { root, command }),
    devStatus: (tid: string, root: string) =>
      get<DevServerStatus>(`${T(tid)}/workspace/dev/status?root=${encodeURIComponent(root)}`),
    devStop: (tid: string, root: string) =>
      post<DevServerStatus>(`${T(tid)}/workspace/dev/stop`, { root }),
    devLogs: (tid: string, root: string) =>
      get<{ log: string; port: number | null; status: string }>(`${T(tid)}/workspace/dev/logs?root=${encodeURIComponent(root)}`),
    // 游戏预览（game 工作台）：静态游戏服务 启动/状态/变更监视/停止/日志。
    gameStart: (tid: string, root: string, entry?: string) =>
      post<GameServerStatus>(`${T(tid)}/workspace/game/start`, { root, entry }),
    gameStatus: (tid: string, root: string) =>
      get<GameServerStatus>(`${T(tid)}/workspace/game/status?root=${encodeURIComponent(root)}`),
    gameChanges: (tid: string, root: string) =>
      get<{ changedAt: number | null; changed: boolean }>(`${T(tid)}/workspace/game/changes?root=${encodeURIComponent(root)}`),
    gameStop: (tid: string, root: string) =>
      post<GameServerStatus>(`${T(tid)}/workspace/game/stop`, { root }),
    gameLogs: (tid: string, root: string) =>
      get<{ log: string; port: number | null; status: string }>(`${T(tid)}/workspace/game/logs?root=${encodeURIComponent(root)}`),
    /** 游戏资源带认证拉取 → blob URL（资源页签缩略图/音频/文本预览用）。
     *  走 /game/asset 原始字节端点（/workspace/file 是 UTF-8 文本语义，
     *  二进制资产会损坏）。 */
    assetBlob: async (tid: string, path: string, root: string): Promise<string> => {
      const token = getToken();
      const url = `${BASE}/tenants/${tid}/workspace/game/asset?path=${encodeURIComponent(path)}${root ? `&root=${encodeURIComponent(root)}` : ""}`;
      const res = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
      if (!res.ok) throw new Error(`资源拉取失败（${res.status}）`);
      return URL.createObjectURL(await res.blob());
    },
    /** 游戏资源 <audio> 直连 URL（带 token 的 fetch 无法用于媒体元素——
     *  音频预览先经 assetBlob 转 blob URL 再赋 src）。 */
    assetUrl: (tid: string, path: string, root: string) =>
      `${BASE}/tenants/${tid}/workspace/game/asset?path=${encodeURIComponent(path)}${root ? `&root=${encodeURIComponent(root)}` : ""}`,
    /** 业务工作台：任意文件原始字节带认证拉取 → blob URL（图片/PDF/音视频
     *  预览与下载；/workspace/file 是 UTF-8 文本语义，二进制会损坏）。 */
    rawBlob: async (tid: string, path: string, root?: string): Promise<string> => {
      const token = getToken();
      const url = `${BASE}/tenants/${tid}/workspace/raw?path=${encodeURIComponent(path)}${root ? `&root=${encodeURIComponent(root)}` : ""}`;
      const res = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
      if (!res.ok) throw new Error(`文件拉取失败（${res.status}）`);
      return URL.createObjectURL(await res.blob());
    },
    /** 业务工作台 raw 直连 URL（<img>/<object> 等无法带 Authorization 头的
     *  场景先经 rawBlob 转 blob URL 再赋 src；download=1 触发浏览器下载）。 */
    rawUrl: (tid: string, path: string, root?: string, download = false) =>
      `${BASE}/tenants/${tid}/workspace/raw?path=${encodeURIComponent(path)}${root ? `&root=${encodeURIComponent(root)}` : ""}${download ? "&download=1" : ""}`,
    /** 业务工作台：二进制文件写入（multipart 上传；图片编辑回写/上传新文件）。 */
    rawUpload: async (tid: string, path: string, file: Blob, root?: string): Promise<{ path: string; size: number }> => {
      const form = new FormData();
      form.append("path", path);
      if (root) form.append("root", root);
      form.append("file", file, path.split("/").pop() || "file");
      const token = getToken();
      const res = await fetch(`${BASE}/tenants/${tid}/workspace/raw`, {
        method: "POST",
        headers: token ? { Authorization: `Bearer ${token}` } : {},
        body: form,
      });
      if (!res.ok) {
        const text = await res.text().catch(() => "");
        throw new Error(text || `上传失败（${res.status}）`);
      }
      return res.json();
    },
    /** 业务工作台文档：Word/Excel/PPT 结构化内容 / PDF 元信息（在线查看/编辑）。 */
    docRead: (tid: string, path: string, root?: string) =>
      get<import("../types").DocReadResponse & {version: string}>(
        `${T(tid)}/workspace/doc/read?path=${encodeURIComponent(path)}${root ? `&root=${encodeURIComponent(root)}` : ""}`),
    /** 业务工作台文档：结构化编辑结果写回原文档（保留既有样式；原子写）。 */
    docSave: (tid: string, path: string, payload: unknown, root?: string) =>
      post<{ ok: true; path: string; size: number }>(`${T(tid)}/workspace/doc/save`, { path, payload, root }),
    /** 业务工作台 PDF：单页渲染 PNG 带认证拉取 → blob URL（1 基页码）。 */
    pdfPageBlob: async (tid: string, path: string, page: number, width: number, root?: string): Promise<string> => {
      const token = getToken();
      const url = `${BASE}/tenants/${tid}/workspace/doc/pdf-page?path=${encodeURIComponent(path)}&page=${page}&width=${width}${root ? `&root=${encodeURIComponent(root)}` : ""}`;
      const res = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
      if (!res.ok) {
        const text = await res.text().catch(() => "");
        let msg = `PDF 页渲染失败（${res.status}）`;
        try {
          const parsed = JSON.parse(text);
          if (typeof parsed?.detail === "string") msg = parsed.detail;
        } catch {
          /* ignore */
        }
        throw new Error(msg);
      }
      return URL.createObjectURL(await res.blob());
    },
    // 移动工作台：项目类型识别（Studio 形态自动切换）+ 设备发现。
    projectType: (tid: string, root?: string) =>
      get<ProjectTypeInfo>(`${T(tid)}/workspace/project-type${root ? `?root=${encodeURIComponent(root)}` : ""}`),
    // 工作台插件安装态（插件管理 + 安装制）：列表 / 轻量已安装列表 / 四动作。
    plugins: (tid: string) =>
      get<{ items: WorkbenchPluginState[] }>(`${T(tid)}/workspace/plugins`),
    installedPlugins: (tid: string) =>
      get<{ items: string[] }>(`${T(tid)}/workspace/plugins/installed`),
    pluginAction: (tid: string, pluginId: string, action: "install" | "uninstall" | "enable" | "disable") =>
      post<{ pluginId: string; installed: boolean; enabled?: boolean }>(
        `${T(tid)}/workspace/plugins/${encodeURIComponent(pluginId)}/${action}`, {},
      ),
    devices: (tid: string) =>
      get<DeviceList>(`${T(tid)}/workspace/devices`),
    // 移动预览（flutter run）：启动/状态/停止/日志 + 帧长轮询。
    mobileStart: (tid: string, root: string, mode: "mirror" | "web", deviceId?: string) =>
      post<MobilePreviewStatus>(`${T(tid)}/workspace/mobile/start`, { root, mode, deviceId }),
    mobileStatus: (tid: string, root: string) =>
      get<MobilePreviewStatus>(`${T(tid)}/workspace/mobile/status?root=${encodeURIComponent(root)}`),
    mobileStop: (tid: string, root: string) =>
      post<MobilePreviewStatus>(`${T(tid)}/workspace/mobile/stop`, { root }),
    mobileLogs: (tid: string, root: string) =>
      get<{ log: string; port: number | null; status: string }>(`${T(tid)}/workspace/mobile/logs?root=${encodeURIComponent(root)}`),
    mobileFrameWait: (tid: string, root: string, wait = 8) =>
      get<{ frameUrl?: string; timeout?: boolean; stopped?: boolean }>(
        `${T(tid)}/workspace/mobile/frame-wait?root=${encodeURIComponent(root)}&wait=${wait}`),
    /** 镜像预览交互：相对坐标 (0..1) 点击注入设备/模拟器（Android adb input tap；
     *  iOS CGEvent）。settle = 注入后等 UI 反应的秒数（软渲染模拟器更新慢）。 */
    mobileTap: (tid: string, root: string, x: number, y: number) =>
      post<{ ok: boolean; x: number; y: number; settle?: number }>(`${T(tid)}/workspace/mobile/tap`, { root, x, y }),
    /** 拉帧（带认证）：返回 blob 供 <img> 渲染（URL.createObjectURL）。 */
    mobileFrame: async (tid: string, root: string): Promise<string | null> => {
      const token = getToken();
      // BASE 已是 /api——曾写成 `${BASE}/api/...` 双前缀 404，镜像永远等首帧。
      const url = `${BASE}/tenants/${tid}/workspace/mobile/frame?root=${encodeURIComponent(root)}&t=${Date.now()}`;
      const res = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
      if (!res.ok) return null;
      return URL.createObjectURL(await res.blob());
    },
    /** 启动 Android 设备 H264 实时流（screenrecord 透传）。 */
    mobileStreamStart: (tid: string, root: string, deviceId: string) =>
      post<{ ok: boolean; codec: string; reused: boolean }>(`${T(tid)}/workspace/mobile/stream/start`, { root, deviceId }),
    /** H264 流 SSE 订阅：返回带 Authorization 的 EventSource（SSE 原生不支持
     *  头部认证——后端 query 传 token 不可行（改动大），此处用 fetch 流式读
     *  + 手工解析 SSE 事件。返回值是异步生成器，逐块产出 Uint8Array。 */
    mobileStreamChunks: async function* (tid: string, root: string): AsyncGenerator<Uint8Array> {
      const token = getToken();
      const url = `${BASE}/tenants/${tid}/workspace/mobile/stream?root=${encodeURIComponent(root)}`;
      const res = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
      if (!res.ok || !res.body) throw new Error("流订阅失败");
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) return;
        buf += decoder.decode(value, { stream: true });
        // SSE 事件以空行分隔；data: 行 base64 解码
        let idx: number;
        while ((idx = buf.indexOf("\n\n")) >= 0) {
          const event = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          const dataLine = event.split("\n").find((l) => l.startsWith("data: "));
          if (!dataLine) continue; // comment 心跳行跳过
          const b64 = dataLine.slice(6);
          if (b64.length === 0) continue;
          const bin = atob(b64);
          const out = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
          yield out;
        }
      }
    },
    /** 视频流会话状态。 */
    mobileStreamStatus: (tid: string, root: string) =>
      get<{ active: boolean; codec?: string; subscribers?: number; historyBytes?: number }>(
        `${T(tid)}/workspace/mobile/stream/status?root=${encodeURIComponent(root)}`),
    /** 停止视频流会话。 */
    mobileStreamStop: (tid: string, root: string) =>
      post<{ ok: boolean }>(`${T(tid)}/workspace/mobile/stream/stop`, { root }),
    // 终端（PTY 会话 + 帧式长轮询；帧语义参考 sidebar 宿主终端服务）。
    terminalList: (tid: string) =>
      get<{ items: TerminalSessionInfo[]; maxSessions: number }>(`${T(tid)}/workspace/terminals`),
    terminalOpen: (tid: string, root?: string, cols?: number, rows?: number) =>
      post<{ sessionId: string; snapshot: TerminalFrame; info: TerminalSessionInfo }>(`${T(tid)}/workspace/terminals`, { root, cols, rows }),
    terminalFrames: (tid: string, sid: string, opts?: { wait?: number; attach?: boolean }) =>
      get<{ frames: TerminalFrame[]; info: TerminalSessionInfo | null }>(
        `${T(tid)}/workspace/terminals/${encodeURIComponent(sid)}/frames?wait=${opts?.wait ?? 15}${opts?.attach ? "&attach=1" : ""}`),
    terminalInput: (tid: string, sid: string, data: string) =>
      post<{ ok: true }>(`${T(tid)}/workspace/terminals/${encodeURIComponent(sid)}/input`, { data }),
    terminalResize: (tid: string, sid: string, cols: number, rows: number) =>
      post<{ ok: true }>(`${T(tid)}/workspace/terminals/${encodeURIComponent(sid)}/resize`, { cols, rows }),
    terminalClose: (tid: string, sid: string) =>
      post<{ ok: boolean }>(`${T(tid)}/workspace/terminals/${encodeURIComponent(sid)}/close`, {}),
    // SSH 远程（主机档案 + 远程交互终端）：帧语义与本地终端完全一致，
    // 前端 TerminalView 经 mode="ssh" 复用同一渲染/轮询逻辑。
    sshHosts: (tid: string) =>
      get<SshHost[]>(`${T(tid)}/workspace/ssh/hosts`),
    sshHostCreate: (tid: string, body: SshHostInput) =>
      post<SshHost>(`${T(tid)}/workspace/ssh/hosts`, body),
    sshHostUpdate: (tid: string, hostId: string, body: Partial<SshHostInput>) =>
      put<SshHost>(`${T(tid)}/workspace/ssh/hosts/${hostId}`, body),
    sshHostDelete: (tid: string, hostId: string) =>
      del<{ ok: true }>(`${T(tid)}/workspace/ssh/hosts/${hostId}`),
    sshHostProbe: (tid: string, hostId: string) =>
      post<{ ok: boolean; fingerprint: string; keyType: string; banner: string | null }>(`${T(tid)}/workspace/ssh/hosts/${hostId}/probe`, {}),
    sshSessionList: (tid: string) =>
      get<{ items: TerminalSessionInfo[]; maxSessions: number }>(`${T(tid)}/workspace/ssh/sessions`),
    sshSessionOpen: (tid: string, hostId: string, cols?: number, rows?: number) =>
      post<{ sessionId: string; snapshot: TerminalFrame; info: TerminalSessionInfo }>(`${T(tid)}/workspace/ssh/sessions`, { hostId, cols, rows }),
    sshSessionFrames: (tid: string, sid: string, opts?: { wait?: number; attach?: boolean }) =>
      get<{ frames: TerminalFrame[]; info: TerminalSessionInfo | null }>(
        `${T(tid)}/workspace/ssh/sessions/${encodeURIComponent(sid)}/frames?wait=${opts?.wait ?? 15}${opts?.attach ? "&attach=1" : ""}`),
    sshSessionInput: (tid: string, sid: string, data: string) =>
      post<{ ok: true }>(`${T(tid)}/workspace/ssh/sessions/${encodeURIComponent(sid)}/input`, { data }),
    sshSessionResize: (tid: string, sid: string, cols: number, rows: number) =>
      post<{ ok: true }>(`${T(tid)}/workspace/ssh/sessions/${encodeURIComponent(sid)}/resize`, { cols, rows }),
    sshSessionClose: (tid: string, sid: string) =>
      post<{ ok: boolean }>(`${T(tid)}/workspace/ssh/sessions/${encodeURIComponent(sid)}/close`, {}),
  },

  pipelines: {
    list: (tid: string) => get<Pipeline[]>(`${T(tid)}/pipelines`),
    create: (tid: string, body: Partial<Pipeline>) => post<Pipeline>(`${T(tid)}/pipelines`, body),
    remove: (tid: string, pid: string) => del<{ ok: true }>(`${T(tid)}/pipelines/${pid}`),
    run: (tid: string, pid: string, artifactId?: string) =>
      post<PipelineRun>(`${T(tid)}/pipelines/${pid}/run`, { artifactId }),
    runSync: (tid: string, pid: string) => post<PipelineRun>(`${T(tid)}/pipelines/${pid}/run-sync`, {}),
    runs: (tid: string) => get<PipelineRun[]>(`${T(tid)}/pipeline-runs`),
  },

  environments: {
    list: (tid: string) => get<Environment[]>(`${T(tid)}/environments`),
    create: (tid: string, body: Partial<Environment> & { password?: string }) =>
      post<Environment>(`${T(tid)}/environments`, body),
    update: (tid: string, eid: string, body: Partial<Environment> & { password?: string }) =>
      patch<Environment>(`${T(tid)}/environments/${eid}`, body),
    remove: (tid: string, eid: string) => del<{ ok: true }>(`${T(tid)}/environments/${eid}`),
    reveal: (tid: string, eid: string) => post<{ password: string | null }>(`${T(tid)}/environments/${eid}/reveal`),
  },

  deployments: {
    list: (tid: string) => get<Deployment[]>(`${T(tid)}/deployments`),
    create: (tid: string, body: { artifactId: string; environmentId: string; notes?: string }) =>
      post<Deployment>(`${T(tid)}/deployments`, body),
  },

  monitors: {
    list: (tid: string) => get<Monitor[]>(`${T(tid)}/monitors`),
    create: (tid: string, body: Partial<Monitor> & { environmentId?: string }) =>
      post<Monitor>(`${T(tid)}/monitors`, body),
    update: (tid: string, mid: string, body: Partial<Monitor>) =>
      patch<Monitor>(`${T(tid)}/monitors/${mid}`, body),
    remove: (tid: string, mid: string) => del<{ ok: true }>(`${T(tid)}/monitors/${mid}`),
    check: (tid: string, mid: string) => post<Monitor>(`${T(tid)}/monitors/${mid}/check`),
    checkAll: (tid: string) => post<Monitor[]>(`${T(tid)}/monitors/check-all`),
  },

  alerts: {
    list: (tid: string) => get<Alert[]>(`${T(tid)}/alerts`),
    update: (tid: string, aid: string, status: Alert["status"]) =>
      patch<Alert & { pushed: AlertDelivery[] }>(`${T(tid)}/alerts/${aid}`, { status }),
    create: (tid: string, body: {
      title: string; severity?: Alert["severity"]; detail?: string;
      environmentId?: string; monitorId?: string; notifiedUserIds?: string[]; push?: boolean;
    }) => post<Alert>(`${T(tid)}/alerts`, body),
    // channelIds 只能缩小范围；不传表示推给所有符合条件（启用且已订阅）的通道。
    resend: (tid: string, aid: string, channelIds?: string[]) =>
      post<{ deliveries: AlertDelivery[] }>(`${T(tid)}/alerts/${aid}/resend`, channelIds ? { channelIds } : {}),
  },

  alertChannels: {
    list: (tid: string) => get<AlertChannel[]>(`${T(tid)}/alert-channels`),
    create: (tid: string, body: AlertChannelInput) => post<AlertChannel>(`${T(tid)}/alert-channels`, body),
    update: (tid: string, cid: string, body: Partial<AlertChannelInput>) =>
      patch<AlertChannel>(`${T(tid)}/alert-channels/${cid}`, body),
    remove: (tid: string, cid: string) => del<{ ok: true }>(`${T(tid)}/alert-channels/${cid}`),
    test: (tid: string, cid: string) => post<AlertDelivery>(`${T(tid)}/alert-channels/${cid}/test`),
    deliveries: (tid: string, channelId?: string, limit = 20) =>
      get<AlertDelivery[]>(
        `${T(tid)}/alert-channels/deliveries?limit=${limit}${channelId ? `&channelId=${encodeURIComponent(channelId)}` : ""}`,
      ),
  },

  coderepos: {
    connections: (tid: string) => get<GitlabConnection[]>(`${T(tid)}/gitlab/connections`),
    createConnection: (tid: string, body: { name: string; baseUrl: string; token: string; insecureTls?: boolean }) =>
      post<GitlabConnection>(`${T(tid)}/gitlab/connections`, body),
    updateConnection: (tid: string, cid: string, body: Partial<{ name: string; baseUrl: string; token: string; insecureTls: boolean }>) =>
      patch<GitlabConnection>(`${T(tid)}/gitlab/connections/${cid}`, body),
    removeConnection: (tid: string, cid: string) => del<{ ok: true }>(`${T(tid)}/gitlab/connections/${cid}`),
    syncConnection: (tid: string, cid: string) =>
      post<{ ok: boolean; count: number; connection: GitlabConnection }>(`${T(tid)}/gitlab/connections/${cid}/sync`),

    repos: (tid: string, q?: string, connectionId?: string) =>
      get<GitRepo[]>(`${T(tid)}/repos${q || connectionId ? `?${[
        q ? `q=${encodeURIComponent(q)}` : "", connectionId ? `connection_id=${connectionId}` : "",
      ].filter(Boolean).join("&")}` : ""}`),
    repo: (tid: string, rid: string) => get<GitRepo>(`${T(tid)}/repos/${rid}`),

    myRequests: (tid: string) => get<RepoAccessRequest[]>(`${T(tid)}/repo-access-requests/mine`),
    requests: (tid: string) => get<RepoAccessRequest[]>(`${T(tid)}/repo-access-requests`),
    requestAccess: (tid: string, rid: string, body: { role: RepoAccessRole; reason?: string }) =>
      post<RepoAccessRequest>(`${T(tid)}/repos/${rid}/access-requests`, body),
    approve: (tid: string, requestId: string, body?: { role?: RepoAccessRole; note?: string }) =>
      post<RepoAccessRequest>(`${T(tid)}/repo-access-requests/${requestId}/approve`, body),
    reject: (tid: string, requestId: string, note?: string) =>
      post<RepoAccessRequest>(`${T(tid)}/repo-access-requests/${requestId}/reject`, { note }),
    revoke: (tid: string, rid: string, userId: string) =>
      del<{ ok: true }>(`${T(tid)}/repos/${rid}/access/${userId}`),
  },

  jenkins: {
    connections: (tid: string) => get<JenkinsConnection[]>(`${T(tid)}/jenkins/connections`),
    createConnection: (tid: string, body: { name: string; baseUrl: string; username: string; token: string; insecureTls?: boolean }) =>
      post<JenkinsConnection>(`${T(tid)}/jenkins/connections`, body),
    updateConnection: (tid: string, cid: string, body: Partial<{ name: string; baseUrl: string; username: string; token: string; insecureTls: boolean }>) =>
      patch<JenkinsConnection>(`${T(tid)}/jenkins/connections/${cid}`, body),
    removeConnection: (tid: string, cid: string) => del<{ ok: true }>(`${T(tid)}/jenkins/connections/${cid}`),
    testConnection: (tid: string, cid: string) =>
      post<{ ok: boolean; account?: string; connection: JenkinsConnection }>(`${T(tid)}/jenkins/connections/${cid}/test`),
    jobs: (tid: string, cid: string, q?: string) =>
      get<{ jobs: JenkinsJob[] }>(`${T(tid)}/jenkins/connections/${cid}/jobs${q ? `?q=${encodeURIComponent(q)}` : ""}`),

    bindPipeline: (tid: string, pid: string, body: { connectionId: string | null; job: string | null }) =>
      put<Pipeline>(`${T(tid)}/pipelines/${pid}/jenkins`, body),
    lastBuild: (tid: string, pid: string) =>
      get<{ job: string | null; lastBuild?: { number: number; building: boolean; result: string | null; url?: string | null; duration?: number } | null; error?: string }>(`${T(tid)}/pipelines/${pid}/jenkins/last-build`),
  },

  integrations: {
    summary: (tid: string) => get<IntegrationsSummary>(`${T(tid)}/integrations`),
    activate: (tid: string, kind: "gitlab" | "jenkins", cid: string) =>
      post<GitlabConnection | JenkinsConnection>(`${T(tid)}/integrations/${kind}/connections/${cid}/activate`, {}),

    createGitlab: (tid: string, body: { name: string; baseUrl: string; token: string; insecureTls?: boolean; isActive?: boolean }) =>
      post<GitlabConnection>(`${T(tid)}/integrations/gitlab/connections`, body),
    updateGitlab: (tid: string, cid: string, body: Partial<{ name: string; baseUrl: string; token: string; insecureTls: boolean }>) =>
      patch<GitlabConnection>(`${T(tid)}/integrations/gitlab/connections/${cid}`, body),
    removeGitlab: (tid: string, cid: string) => del<{ ok: true }>(`${T(tid)}/integrations/gitlab/connections/${cid}`),

    createJenkins: (tid: string, body: { name: string; baseUrl: string; username: string; token: string; insecureTls?: boolean; isActive?: boolean }) =>
      post<JenkinsConnection>(`${T(tid)}/integrations/jenkins/connections`, body),
    updateJenkins: (tid: string, cid: string, body: Partial<{ name: string; baseUrl: string; username: string; token: string; insecureTls: boolean }>) =>
      patch<JenkinsConnection>(`${T(tid)}/integrations/jenkins/connections/${cid}`, body),
    removeJenkins: (tid: string, cid: string) => del<{ ok: true }>(`${T(tid)}/integrations/jenkins/connections/${cid}`),

    createStorage: (tid: string, body: { name: string; endpoint: string; accessKey: string; secretKey: string; bucket: string; useTls?: boolean }) =>
      post<StorageEndpointView>(`${T(tid)}/integrations/storage/endpoints`, body),
    updateStorage: (tid: string, eid: string, body: Partial<{ name: string; endpoint: string; accessKey: string; secretKey: string; bucket: string; useTls: boolean }>) =>
      put<StorageEndpointView>(`${T(tid)}/integrations/storage/endpoints/${eid}`, body),
    removeStorage: (tid: string, eid: string) => del<{ ok: true }>(`${T(tid)}/integrations/storage/endpoints/${eid}`),
    activateStorage: (tid: string, eid: string) =>
      post<StorageEndpointView & { reachable: boolean }>(`${T(tid)}/integrations/storage/endpoints/${eid}/activate`, {}),
    testStorage: (tid: string, body: { endpoint: string; accessKey: string; secretKey: string; bucket: string; useTls?: boolean }) =>
      post<{ ok: boolean; bucketExists: boolean; bucket: string }>(`${T(tid)}/integrations/storage/test`, body),

    // Prometheus 端点（平台级，超管；同 MinIO 口径）。
    createPrometheus: (tid: string, body: { name: string; baseUrl: string; username?: string; password?: string; insecureTls?: boolean }) =>
      post<PrometheusEndpointView>(`${T(tid)}/integrations/prometheus/endpoints`, body),
    updatePrometheus: (tid: string, eid: string, body: Partial<{ name: string; baseUrl: string; username: string; password: string; insecureTls: boolean }>) =>
      put<PrometheusEndpointView>(`${T(tid)}/integrations/prometheus/endpoints/${eid}`, body),
    removePrometheus: (tid: string, eid: string) => del<{ ok: true }>(`${T(tid)}/integrations/prometheus/endpoints/${eid}`),
    activatePrometheus: (tid: string, eid: string) =>
      post<PrometheusEndpointView & { reachable: boolean }>(`${T(tid)}/integrations/prometheus/endpoints/${eid}/activate`, {}),
    testPrometheus: (tid: string, body: { baseUrl: string; username?: string; password?: string; insecureTls?: boolean; endpointId?: string }) =>
      post<{ version: string; reachable: boolean }>(`${T(tid)}/integrations/prometheus/test`, body),
  },

  // Prometheus 查询代理（monitoring 权限；走集成页激活端点）。
  prometheus: {
    query: (tid: string, query: string) =>
      get<{ query: string; result: PromSample[] }>(`${T(tid)}/monitors/prometheus/query?query=${encodeURIComponent(query)}`),
    queryRange: (tid: string, query: string, start: number, end: number, step = "60s") =>
      get<{ query: string; start: number; end: number; step: string; result: PromSeries[] }>(
        `${T(tid)}/monitors/prometheus/query-range?query=${encodeURIComponent(query)}&start=${start}&end=${end}&step=${encodeURIComponent(step)}`),
    metrics: (tid: string, q = "", limit = 50) =>
      get<{ items: { name: string }[] }>(`${T(tid)}/monitors/prometheus/metrics?q=${encodeURIComponent(q)}&limit=${limit}`),
    targets: (tid: string) =>
      get<{ items: PromTarget[] }>(`${T(tid)}/monitors/prometheus/targets`),
    syncAlerts: (tid: string) =>
      post<PromSyncResult>(`${T(tid)}/monitors/prometheus/sync`, {}),
  },

  chat: {
    conversations: (tid: string, opts?: { projectId?: string; unassigned?: boolean }) => {
      const q = new URLSearchParams();
      if (opts?.projectId) q.set("projectId", opts.projectId);
      if (opts?.unassigned) q.set("unassigned", "1");
      const qs = q.toString();
      return get<Conversation[]>(`${T(tid)}/conversations${qs ? `?${qs}` : ""}`);
    },
    createConversation: (tid: string, opts?: { projectId?: string; title?: string; context?: Record<string, unknown> }) =>
      post<Conversation>(`${T(tid)}/conversations`, { projectId: opts?.projectId, title: opts?.title, context: opts?.context }),
    messages: (tid: string, cid: string) => get<import("../types").ChatMessage[]>(`${T(tid)}/conversations/${cid}/messages`),
    send: (tid: string, cid: string, content: string, context?: Record<string, unknown>, confirm = false, opts?: { async?: boolean; sync?: boolean }) =>
      post<import("./chat-run").ChatSendResult>(
        `${T(tid)}/conversations/${cid}/messages`, { content, context, confirm, async: opts?.async, sync: opts?.sync },
      ),
    quick: (tid: string, content: string, context?: Record<string, unknown>, opts?: { conversationId?: string; projectId?: string; confirm?: boolean; async?: boolean; sync?: boolean }) =>
      post<import("./chat-run").ChatQuickResult>(
        `${T(tid)}/chat`, { content, context, conversationId: opts?.conversationId, projectId: opts?.projectId, confirm: opts?.confirm, async: opts?.async, sync: opts?.sync },
      ),
    // 轮询异步 chat 任务（长任务模式）：running 返回 events 进展，结束返回 assistantMessage。
    runStatus: (tid: string, runId: string) =>
      get<import("./chat-run").ChatRunStatus>(`${T(tid)}/chat-runs/${runId}`),
    remove: (tid: string, cid: string) => del<{ ok: true }>(`${T(tid)}/conversations/${cid}`),
    updateConversation: (tid: string, cid: string, body: { title?: string; context?: Record<string, unknown> }) =>
      patch<Conversation>(`${T(tid)}/conversations/${cid}`, body),
    cancel: (tid: string, cid: string) =>
      post<{ cancelled: boolean }>(`${T(tid)}/conversations/${cid}/cancel`),
  },
};

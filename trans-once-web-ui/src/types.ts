// Domain model shared by the UI and the FastAPI backend (camelCase API).

export type AuthUser = {
  id: string;
  email: string;
  name: string;
  avatar?: string | null;
  isSuperAdmin: boolean;
  status?: string;
  authProvider?: "password" | "microsoft" | "oidc";
  createdAt?: string;
};

// 登录页在未认证状态下需要知道的开关（GET /api/auth/config）。
export type AuthConfig = {
  passwordLoginEnabled: boolean;
  registrationEnabled: boolean;
  microsoftEnabled: boolean;
  oidcEnabled: boolean;
  oidcDisplayName: string;
  ldapEnabled: boolean;
  ldapDisplayName: string;
};

// 超级管理员的登录设置（GET/PUT /api/auth/settings）；secret 只回掩码。
export type AuthSettings = {
  passwordLoginEnabled: boolean;
  registrationEnabled: boolean;
  microsoft: {
    enabled: boolean;
    tenantId: string;
    clientId: string;
    hasClientSecret: boolean;
    clientSecretMasked?: string | null;
  };
  oidc: {
    enabled: boolean;
    issuerUrl: string;
    clientId: string;
    hasClientSecret: boolean;
    clientSecretMasked?: string | null;
    displayName: string;
    scope: string;
  };
  ldap: {
    enabled: boolean;
    host: string;
    port: number;
    security: "plain" | "starttls" | "ldaps";
    bindDn: string;
    baseDn: string;
    userFilter: string;
    usernameAttr: string;
    mailAttr: string;
    displayNameAttr: string;
    displayName: string;
    hasClientSecret: boolean;
    clientSecretMasked?: string | null;
  };
};

export type Permission = { id: string; label: string; group: string };

// 平台用户目录（超管视角，转让超管身份用）
export type PlatformUser = {
  id: string;
  email: string;
  name: string;
  isSuperAdmin: boolean;
  status?: string | null;
  authProvider?: string;
  createdAt?: string | null;
};

export type Role = {
  id: string;
  tenantId: string;
  name: string;
  description?: string | null;
  permissions: string[];
  isSystem?: boolean;
  createdAt?: string;
};

export type Member = {
  id: string;
  userId: string;
  name: string;
  email: string;
  avatar?: string | null;
  roleId?: string | null;
  roleName?: string | null;
  status: "active" | "invited" | "pending" | "disabled";
  isTenantAdmin: boolean;
  isSuperAdmin?: boolean;
  joinedAt?: string | null;
  agentId?: string | null;
  tempPassword?: string | null;
};

export type JoinRequest = {
  id: string;
  tenantId: string;
  userId: string;
  name: string;
  email: string;
  message?: string | null;
  status: "pending" | "approved" | "rejected";
  createdAt: string;
};

export type Agent = {
  id: string;
  tenantId: string;
  ownerUserId?: string | null;
  ownerName?: string | null;
  name: string;
  provider: "auto" | "transcode" | "claude" | "opencode";
  model?: string | null;
  description?: string | null;
  systemPrompt?: string | null;
  tools?: string[];
  isDefault?: boolean;
  status?: string;
  createdAt?: string;
};

export type Tenant = {
  id: string;
  name: string;
  slug: string;
  description?: string | null;
  logo?: string | null;
  joinPolicy?: string;
  status?: string;
  createdAt?: string;
};

export type TenantSummary = {
  tenant: Tenant;
  role?: Role | null;
  permissions?: string[];
  isTenantAdmin: boolean;
  isSuperAdmin?: boolean;
  membershipStatus?: string | null;
  memberCount?: number;
  agent?: Agent | null;
};

export type TenantDetail = TenantSummary & {
  permissions: string[];
  memberCount: number;
  members: Member[];
  roles: Role[];
  agents: Agent[];
  joinRequests: JoinRequest[];
  myAgent: Agent;
};

export type Project = {
  id: string;
  tenantId: string;
  name: string;
  description?: string | null;
  status?: string;
  systemCount?: number;
  createdAt: string;
};

export type System = {
  id: string;
  projectId: string;
  name: string;
  description?: string | null;
  codebases?: Codebase[];
  createdAt: string;
};

export type Codebase = {
  id: string;
  systemId: string;
  name: string;
  repoUrl?: string | null;
  language?: string | null;
  defaultBranch?: string | null;
  repoId?: string | null;
  repoPath?: string | null;
};

export type ChatMessage = {
  id?: string;
  role: "user" | "assistant" | "system";
  content: string;
  timestamp?: string;
  createdAt?: string;
  intent?: string | null;
  actionResult?: ActionResult | null;
};

export type ActionResult = {
  kind: string;
  items?: unknown[];
  item?: unknown;
  error?: string;
  [key: string]: unknown;
};

export type Conversation = {
  id: string;
  tenantId: string;
  userId: string;
  agentId: string;
  /** 会话可选归属的项目（本地工作台「项目 → 对话」树）；NULL = 未分组。 */
  projectId?: string | null;
  title: string;
  context?: Record<string, unknown>;
  createdAt: string;
  updatedAt: string;
};

export type Meeting = {
  id: string;
  tenantId?: string;
  projectId?: string | null;
  title: string;
  rawNotes: string;
  transcript?: string | null;
  participants: { name: string; role?: string }[];
  source: "manual" | "upload" | "transcription";
  status?: "draft" | "extracted";
  createdAt: string;
};

export type Requirement = {
  id: string;
  tenantId?: string;
  projectId?: string | null;
  title: string;
  description?: string | null;
  status: "draft" | "designing" | "completed";
  priority?: "low" | "medium" | "high" | null;
  acceptanceCriteria: string[];
  sourceMeetingId?: string | null;
  prototype?: string | null;
  architecture?: Architecture;
  designStatus?: "draft" | "designed";
  artifact?: string | null;
  createdAt: string;
};

// Agent 产出的列表项既可能是字符串，也可能是结构化对象——渲染端需兼容两种形态。
export type FlowSpec = string | { name?: string; trigger?: string; steps?: unknown[]; guarantee?: string };
export type RiskSpec = string | { risk?: string; mitigation?: string; description?: string };

export type Architecture = {
  style?: string;
  components?: { name: string; responsibility: string; tech: string }[];
  dataModel?: { table: string; fields: string[] }[];
  apis?: { method: string; path: string; purpose: string }[];
  deployment?: string;
  risks?: RiskSpec[];
  diagram?: string;
};

export type Prototype = {
  summary?: string;
  pages?: { name: string; purpose: string; components: string[] }[];
  flows?: FlowSpec[];
  acceptance?: string[];
};

export type TaskStatus = "queued" | "assigned" | "running" | "reviewing" | "done" | "failed";

export type DevTask = {
  id: string;
  tenantId?: string;
  requirementId: string;
  title: string;
  description?: string | null;
  assigneeKind: "human" | "agent";
  assigneeId?: string | null;
  status: TaskStatus;
  estimate?: string | null;
  acceptanceCriteria: string[];
  agentRunId?: string | null;
  createdAt?: string;
};

export type AgentRunStatus = "queued" | "running" | "succeeded" | "failed";

export type AgentRun = {
  id: string;
  tenantId?: string;
  agentId?: string | null;
  agentName?: string | null;
  taskType: string;
  status: AgentRunStatus;
  input?: string | null;
  output?: string | null;
  events?: { at: string; message: string }[];
  error?: string | null;
  startedAt: string;
  endedAt?: string | null;
};

export type ActivityEvent = {
  id: string;
  tenantId?: string;
  projectId?: string | null;
  actorKind: "human" | "agent" | "system";
  actorId: string;
  type: string;
  payload?: Record<string, unknown>;
  at: string;
};

export type TestRun = {
  id: string;
  requirementId: string;
  status: "pending" | "running" | "passed" | "failed";
  cases: { id: string; title: string; type: string; passed: boolean; simulated?: boolean }[];
  passed: number;
  total: number;
  simulated?: boolean;
  agentRunId?: string | null;
  createdAt: string;
};

export type Artifact = {
  id: string;
  tenantId?: string;
  requirementId?: string | null;
  codebaseId?: string | null;
  pipelineRunId?: string | null;
  name: string;
  type: string;
  version: string;
  content?: string | null;
  checksum?: string | null;
  status: string;
  repoUrl?: string | null;
  /** 上传型制品才有（对象存储里落了文件）；生成型制品只有内联 content。 */
  hasFile?: boolean;
  sizeBytes?: number | null;
  fileType?: string | null;
  uploadedBy?: string | null;
  uploadedAt?: string | null;
  createdAt: string;
};

export type PipelineStage = {
  name: string;
  command?: string;
  status?: string;
  durationMs?: number;
};

export type Pipeline = {
  id: string;
  tenantId?: string;
  projectId?: string | null;
  name: string;
  description?: string | null;
  stages: PipelineStage[];
  trigger: string;
  jenkinsConnectionId?: string | null;
  jenkinsJob?: string | null;
  createdAt: string;
};

export type PipelineRun = {
  id: string;
  pipelineId: string;
  tenantId?: string;
  artifactId?: string | null;
  status: "running" | "succeeded" | "failed";
  stages: PipelineStage[];
  log?: string | null;
  simulated?: boolean;
  jenkinsBuildNumber?: number | null;
  jenkinsBuildUrl?: string | null;
  startedAt: string;
  endedAt?: string | null;
};

export type Environment = {
  id: string;
  tenantId?: string;
  name: string;
  kind: "dev" | "test" | "staging" | "production";
  osType?: "linux" | "windows";
  baseUrl?: string | null;
  ip?: string | null;
  username?: string | null;
  passwordMasked?: string | null;
  hasPassword?: boolean;
  config?: Record<string, unknown>;
  createdAt: string;
};

// --- 代码管理：GitLab 连接、代码库与权限申请 ---

export type RepoAccessRole = "guest" | "reporter" | "developer" | "maintainer";

export const REPO_ROLE_LABELS: Record<RepoAccessRole, string> = {
  guest: "访客",
  reporter: "报告者",
  developer: "开发者",
  maintainer: "管理员",
};

export type GitlabConnection = {
  id: string;
  tenantId?: string;
  name: string;
  baseUrl?: string | null;
  mode: "live";
  status: "active" | "error";
  account?: string | null;
  insecureTls?: boolean;
  isActive?: boolean;
  hasToken?: boolean;
  tokenMasked?: string | null;
  lastSyncAt?: string | null;
  lastError?: string | null;
  repoCount?: number | null;
  createdAt?: string;
};

// --- CI/CD：Jenkins 连接与任务绑定 ---

export type JenkinsConnection = {
  id: string;
  tenantId?: string;
  name: string;
  baseUrl?: string | null;
  username?: string | null;
  status: "active" | "error";
  account?: string | null;
  insecureTls?: boolean;
  isActive?: boolean;
  hasToken?: boolean;
  tokenMasked?: string | null;
  lastSyncAt?: string | null;
  lastError?: string | null;
  boundPipelines?: number | null;
  createdAt?: string;
};

export type JenkinsJob = {
  name: string;
  url?: string | null;
  color?: string | null;
};

// --- 集成配置：统一视图与存储端点 ---

export type StorageEndpoint = {
  id: string;
  name: string;
  endpoint: string;
  accessKey: string;
  hasSecretKey?: boolean;
  secretKeyMasked?: string | null;
  bucket: string;
  useTls: boolean;
  isActive?: boolean;
};

export type StorageEndpointView = StorageEndpoint & {
  hasSecretKey: boolean;
  secretKeyMasked: string | null;
  isActive: boolean;
};

// --- Prometheus 监控端点（平台级，同 MinIO 口径） --------------------------

export type PrometheusEndpoint = {
  id: string;
  name: string;
  baseUrl: string;
  username: string;
  hasPassword?: boolean;
  passwordMasked?: string | null;
  insecureTls: boolean;
  isActive?: boolean;
};

export type PrometheusEndpointView = PrometheusEndpoint & {
  hasPassword: boolean;
  passwordMasked: string | null;
  isActive: boolean;
  /** 创建/激活接口附带的连通性探测结果。 */
  reachable?: boolean;
  version?: string;
};

export type IntegrationsSummary = {
  gitlab: GitlabConnection[];
  jenkins: JenkinsConnection[];
  storage: {
    endpoints: StorageEndpoint[];
    activeEndpoint: string | null;
    /** 是否已有激活端点（false = 未配置，制品上传/下载会直接报错）。 */
    configured: boolean;
  } | null;
  /** Prometheus 监控端点（平台级，超管可见；普通成员为 null）。 */
  prometheus: {
    endpoints: PrometheusEndpoint[];
    activeEndpoint: string | null;
    configured: boolean;
  } | null;
  executionMode: string;
  canManage: { gitlab: boolean; jenkins: boolean; storage: boolean; prometheus: boolean };
};

export type GitRepo = {
  id: string;
  tenantId?: string;
  connectionId: string;
  connectionName?: string | null;
  externalId?: string | null;
  path: string;
  name: string;
  namespace?: string | null;
  webUrl?: string | null;
  description?: string | null;
  defaultBranch?: string | null;
  visibility?: string | null;
  archived?: boolean;
  lastActivityAt?: string | null;
  fetchedAt?: string | null;
  myAccess?: { role: RepoAccessRole; grantedAt?: string | null } | null;
  myRequest?: { id: string; role: RepoAccessRole; status: string } | null;
  members?: RepoAccessGrant[];
};

export type RepoAccessGrant = {
  id: string;
  repoId?: string;
  repoPath?: string | null;
  userId: string;
  userName?: string | null;
  userEmail?: string | null;
  role: RepoAccessRole;
  grantedAt?: string | null;
};

export type RepoAccessRequest = {
  id: string;
  tenantId?: string;
  repoId: string;
  repoPath?: string | null;
  repoName?: string | null;
  userId: string;
  userName?: string | null;
  userEmail?: string | null;
  role: RepoAccessRole;
  reason?: string | null;
  status: "pending" | "approved" | "rejected";
  reviewNote?: string | null;
  reviewedAt?: string | null;
  createdAt: string;
};

export type Deployment = {
  id: string;
  tenantId?: string;
  artifactId: string;
  artifactName?: string | null;
  environmentId?: string | null;
  environment: string;
  status: "pending" | "success" | "failed";
  url?: string | null;
  notes?: string | null;
  simulated?: boolean;
  deployedAt: string;
};

export type Monitor = {
  id: string;
  tenantId?: string;
  environmentId?: string | null;
  environmentName?: string | null;
  name: string;
  url: string;
  method: string;
  expectedStatus: number;
  intervalSeconds: number;
  status: "up" | "down" | "unknown";
  lastCheckedAt?: string | null;
  lastLatencyMs?: number | null;
  lastError?: string | null;
  createdAt: string;
};

// --- Prometheus 监控查询（走集成页激活端点） -------------------------------

/** 即时查询样本：metric 标签 + 最新值。 */
export type PromSample = {
  metric: Record<string, string>;
  value: number | null;
  ts: number | null;
};

/** 范围查询序列：一条时间线 + 采样点。 */
export type PromSeries = {
  metric: Record<string, string>;
  points: { ts: number; value: number | null }[];
};

/** target 巡检条目：Prometheus 抓取对象的健康状态。 */
export type PromTarget = {
  scrapeUrl?: string | null;
  health: "up" | "down" | "unknown" | string;
  lastError?: string | null;
  lastScrape?: number | null;
  labels: Record<string, string>;
};

/** 告警同步结果：计数 + 当前 open 的同步告警。 */
export type PromSyncResult = {
  synced: number;
  created: number;
  merged: number;
  open: Alert[];
};

export type AlertChannelEvent = "monitor" | "manual" | "status";

// 一个告警通道对应一个群机器人。地址和密钥只写不读，接口只返回掩码。
export type AlertChannel = {
  id: string;
  name: string;
  provider: "dingtalk" | "wecom" | "feishu";
  enabled: boolean;
  events: Partial<Record<AlertChannelEvent, boolean>>;
  webhookMasked?: string | null;
  hasSecret?: boolean;
  secretMasked?: string | null;
  createdAt: string;
  updatedAt?: string | null;
};

// 新建或编辑通道时提交的字段。webhook 留空表示不修改；
// 密钥三态：不传保留，空串清除，非空替换。
export type AlertChannelInput = {
  name: string;
  provider: AlertChannel["provider"];
  webhook?: string;
  secret?: string;
  enabled?: boolean;
  events?: Partial<Record<AlertChannelEvent, boolean>>;
};

// 一条推送记录：某个通道为某个事件发送一次的结果。
export type AlertDelivery = {
  id: string;
  alertId?: string | null;
  channelId?: string | null;
  channelName: string;
  provider: AlertChannel["provider"];
  event: AlertChannelEvent | "test";
  status: "sent" | "failed";
  httpStatus?: number | null;
  error?: string | null;
  durationMs?: number | null;
  createdAt: string;
};

export type Alert = {
  id: string;
  tenantId?: string;
  source?: "monitor" | "manual" | "prometheus";
  monitorId?: string | null;
  monitorName?: string | null;
  environmentId?: string | null;
  environmentName?: string | null;
  deploymentId?: string | null;
  createdById?: string | null;
  createdByName?: string | null;
  notifiedUsers?: { id: string; name: string }[];
  deliveries?: AlertDelivery[];
  severity: "info" | "warning" | "critical";
  title: string;
  detail?: string | null;
  status: "open" | "acknowledged" | "resolved";
  createdAt: string;
  acknowledgedAt?: string | null;
  resolvedAt?: string | null;
};

export type Dashboard = {
  counts: {
    meetings: number;
    requirements: number;
    tasks: number;
    testRuns: number;
    artifacts: number;
    repos?: number;
    pipelines: number;
    deployments: number;
    environments: number;
    monitors: number;
    openAlerts: number;
    agents: number;
    members: number;
  };
  requirementsByStatus: Record<string, number>;
  activity: ActivityEvent[];
};

// --- 本地工作台（workspace）---------------------------------------------

export type WorkbenchEntry = {
  name: string;
  type: "file" | "dir";
  size: number;
  modified: string;
};

export type WorkbenchGitStatus = {
  branch: string | null;
  entries: Record<string, "staged" | "modified" | "untracked">;
  /** 字母状态码（A=新增 M=修改 D=删除 R=改名 U=未跟踪）→ VSCode 风格彩色徽标。 */
  letters?: Record<string, string>;
};

/** git 提交历史条目（GitPanel「历史」区）。 */
export type GitCommit = {
  hash: string;
  short: string;
  author: string;
  timestamp: number;
  subject: string;
};

export type WorkbenchFile = {
  path: string;
  content: string;
  size: number;
  truncated: boolean;
};

/** dev server 运行状态（本地工作台「运行」预览真实前端项目）。 */
export type DevServerStatus = {
  /** installing = 依赖缺失/新增未装，自动 npm install 中（装完自动拉起 dev server）。 */
  status: "installing" | "starting" | "running" | "stopped";
  port: number | null;
  pid: number | null;
  command: string | null;
  ready: boolean;
  returnCode: number | null;
  logTail: string | null;
  /** installing/starting 附带：安装原因或依赖缺口诊断（后端生成的中文文案）。 */
  reason?: string | null;
};

/** 游戏静态预览服务状态（game 工作台，参考 ohmygame preview 模式）。 */
export type GameServerStatus = {
  status: "running" | "stopped";
  port: number | null;
  /** 实际服务的入口目录（绝对路径）：dist/ > build/web/ > 根 index.html。 */
  entryDir: string | null;
  ready: boolean;
  /** 入口目录最新 mtime（变更监视基线，前端据此提示刷新预览）。 */
  changedAt: number | null;
  logTail: string | null;
};

/** 工作目录技术栈识别（Studio 形态自动切换依据，纯磁盘证据）。 */
export type ProjectTypeInfo = {
  /** web | flutter | android | ios | rn | godot | unity | unreal。 */
  form: "web" | "flutter" | "android" | "ios" | "rn" | "godot" | "unity" | "unreal";
  /** Studio 面板形态：flutter/android → android；ios → ios；其余 web。 */
  studioForm: "web" | "android" | "ios";
  /** 建议的工作台插件：web/flutter/android/ios/rn → dev；游戏引擎 → game。 */
  workbench: "dev" | "game";
  confidence: "high" | "low";
  evidence: string[];
  suggestedCommand: string;
};

/** 工作台插件安装态（插件管理列表项，注册表元数据在前端 registry）。 */
export type WorkbenchPluginState = {
  pluginId: string;
  installed: boolean;
  enabled: boolean;
  builtin: boolean;
  installedAt: string | null;
  installedBy: string | null;
};

/** 移动设备信息（flutter devices + simctl + adb devices 合并去重）。 */
export type MobileDeviceInfo = {
  id: string;
  name: string;
  platform: "android" | "ios" | "unknown";
  type: "emulator" | "device";
  /** iOS 模拟器才有：Shutdown（未启动，预览时会自动 boot）/ Booted。 */
  state?: "Shutdown" | "Booted" | string;
};

export type DeviceList = {
  items: MobileDeviceInfo[];
  toolchains: { flutter: boolean; adb: boolean; xcodebuild: boolean };
};

/** 移动预览运行状态（flutter run：镜像模式或 Web 壳）。 */
export type MobilePreviewStatus = {
  status: "installing" | "starting" | "running" | "stopped";
  /** mirror = 设备镜像（L1）；web = Flutter Web 壳（L2）；stopped 后为 null。 */
  mode: "mirror" | "web" | null;
  port: number | null;
  pid: number | null;
  command: string | null;
  ready: boolean;
  returnCode: number | null;
  logTail: string | null;
  reason?: string | null;
  deviceId: string | null;
  /** 镜像模式累计帧数（>0 即 running）。 */
  frames: number;
};

/** 终端会话信息（后端持有 PTY/SSH channel；视图可拆卸重接同一个活 shell）。 */
export type TerminalSessionInfo = {
  id: string;
  cwd: string;
  cols: number;
  rows: number;
  state: "running" | "exited";
  exitCode: number | null;
  createdAt: number;
  /** SSH 会话附加字段（本地 PTY 会话无此字段）。 */
  kind?: "ssh";
  hostId?: string;
  hostName?: string;
  error?: string | null;
};

/** 终端帧（长轮询协议）：snapshot 整屏回放 / output 增量 / exit 收尾。 */
export type TerminalFrame =
  | { type: "snapshot"; sequence: number; screen: string; truncated: boolean; info: TerminalSessionInfo }
  | { type: "output"; sequence: number; data: string }
  | { type: "exit"; sequence: number; info: TerminalSessionInfo | null };

/** SSH 远程主机档案（凭证只回有无，永不回明文）。 */
export type SshHost = {
  id: string;
  tenantId: string;
  name: string;
  hostname: string;
  port: number;
  username: string;
  hasPassword: boolean;
  hasPrivateKey: boolean;
  authType: "password" | "key" | "none";
  hostKeyFingerprint: string | null;
  lastProbeOk: boolean | null;
  lastProbeAt: string | null;
  lastProbeError: string | null;
  createdAt: string | null;
};

/** SSH 主机创建/更新入参（凭证字段缺省=保留，空串=清除）。 */
export type SshHostInput = {
  name: string;
  hostname: string;
  port?: number;
  username: string;
  password?: string;
  privateKey?: string;
  privateKeyPassphrase?: string;
  probe?: boolean;
};

// --- 业务工作台文档模型（/workspace/doc/read 返回） ---------------------------

export type DocParagraphRun = { text: string; bold?: boolean; italic?: boolean; underline?: boolean };

export type DocWordParagraph = {
  type: "paragraph";
  index: number;
  style: string;
  heading: number | null;
  text: string;
  runs: DocParagraphRun[];
  list?: "bullet" | "numbered";
  align?: string;
  images?: string[];
};

export type DocWordTable = { type: "table"; index: number; rows: string[][] };
export type DocWordBlock = DocWordParagraph | DocWordTable;
export type DocWordModel = { blocks: DocWordBlock[]; paragraphCount: number; tableCount: number };

export type DocExcelCell = { v: string; f?: string } | null;
export type DocExcelMerge = { r1: number; c1: number; r2: number; c2: number };
export type DocExcelSheet = {
  name: string;
  rows: DocExcelCell[][];
  rowCount: number;
  colCount: number;
  truncated: boolean;
  merges: DocExcelMerge[];
};
export type DocExcelModel = { sheets: DocExcelSheet[]; maxRows: number; maxCols: number };

export type DocPptRun = { text: string; bold?: boolean; italic?: boolean; size?: number; color?: string };
export type DocPptParagraph = { text: string; runs: DocPptRun[]; level?: number; align?: string; size?: number };
export type DocPptShape = {
  index: number;
  name: string;
  x: number;
  y: number;
  w: number;
  h: number;
  fill?: string;
  kind: "text" | "image" | "table" | "other";
  paragraphs?: DocPptParagraph[];
  rows?: string[][];
  src?: string;
};
export type DocPptSlide = { index: number; shapes: DocPptShape[] };
export type DocPptModel = { width: number; height: number; slides: DocPptSlide[] };

export type DocPdfModel = { pages: number; title: string; encrypted: boolean };

export type DocReadResponse =
  | { kind: "word"; doc: DocWordModel }
  | { kind: "excel"; doc: DocExcelModel }
  | { kind: "ppt"; doc: DocPptModel }
  | { kind: "pdf"; doc: DocPdfModel };

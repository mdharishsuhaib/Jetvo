export type Verdict = "pass" | "fail" | "unknown" | "error";

export interface ServiceResult {
  verdict: "pass" | "fail" | "unknown";
  propagation_ms: number | null;
  stop_ms: number;
  leaked_executions: number;
  executions_after_kill: number;
  /** real requests the guard turned away after the budget (absent on older runs) */
  blocked_after_budget?: number;
  per_operation_after_kill: Record<string, number>;
  allowed_after_kill: Record<string, number>;
  still_running: boolean;
  sources_seen: string[];
  finding: string;
  recommendation: string;
}

export interface Sample {
  t: number;
  services: Record<string, { reachable: boolean; enabled?: boolean | null; source?: string; protected?: number; blocked?: number; allowed?: number }>;
}

export interface ScenarioResult {
  name: string;
  title: string;
  description: string;
  fault?: string;
  status: Verdict;
  error?: string;
  api_ms?: number;
  services: Record<string, ServiceResult>;
  samples?: Sample[];
}

export interface Run {
  id: string;
  flag: string;
  status: Verdict | "running";
  started_at: number;
  finished_at?: number;
  services: string[];
  policy: { max_propagation_ms: number; unknown_state: string; protected_operations: string[]; allowed_operations: string[] };
  scenarios: ScenarioResult[];
}

export interface RunSummary {
  id: string;
  flag: string;
  status: Verdict;
  started_at: number;
  scenarios: { name: string; status: Verdict }[];
}

export interface LiveScenario {
  phase: "arming" | "armed" | "fault" | "kill" | "done";
  fault?: string;
  samples: Sample[];
  result: ScenarioResult | null;
}

export interface LiveRun {
  id: string;
  flag: string;
  status: Verdict | "running";
  current: string | null;
  scenarios: string[];
  live: Record<string, LiveScenario>;
  log: { type: string; message?: string; at: number }[];
  started_at: number;
  finished_at: number | null;
}

export interface Config {
  flags: Record<string, Run["policy"] & { criticality: string }>;
  services: Record<string, { url: string; proxy: string | null }>;
  scenarios: { name: string; title: string; description: string }[];
  flagsmith_url: string;
}

export interface Status {
  error?: string;
  flags: Record<string, boolean | null>;
  services: Record<string, { reachable: boolean; flags?: Record<string, { enabled: boolean | null; source: string; detail: string }>; rates?: Record<string, number> }>;
}

export type VStatus = "VERIFIED" | "FAILED" | "UNKNOWN";

export interface GuardRow {
  service: string;
  instance_id: string | null;
  url: string;
  registered: boolean;
  guard: string;
  status: VStatus;
  reason: string;
  decision: "allow" | "deny" | null;
  observed_flag: boolean | null;
  source: string | null;
  config_age_ms: number | null;
  probe_rtt_ms: number;
  nonce: string;
  evaluated_at: number | null;
  heartbeat_age_ms: number | null;
  /** absent on receipts recorded before this field existed */
  protection?: "proven-off" | "blocked-unproven" | "still-runs" | "no-answer";
  sdk?: { name: string; version?: string } | null;
  traffic?: Traffic;
}

/** Counters of REAL requests reported by the guard itself. Jetvo generates none. */
export interface Traffic {
  reported: boolean;
  executed_total?: number; blocked_total?: number; counting_since?: number; collected_at?: number;
  executed_delta?: number | null; blocked_delta?: number | null; window_ms?: number | null;
}
export interface TrafficSummary {
  guards_reporting: number; guards_silent: number;
  executed_since_last: number | null; blocked_since_last: number | null;
  executed_total: number; blocked_total: number; note: string;
}

export interface Receipt {
  id: string;
  incident_id: string | null;
  note?: string | null;
  flag: string;
  created_at: number;
  verdict: VStatus;
  headline: string;
  scope: string;
  requested: { enabled: boolean | null; updated_at?: string; error?: string | null };
  policy: { max_staleness_ms: number };
  summary: { guards: number; instances: number; verified: number; failed: number; unknown: number };
  traffic?: TrafficSummary;
  guards: GuardRow[];
  risks: string[];
  previous_sha256: string | null;
  integrity: { sha256: string; hmac_sha256?: string };
}

export interface SweepSummary {
  id: string;
  flag: string;
  verdict: VStatus;
  created_at: number;
  incident_id: string | null;
  sha256: string;
  summary: Receipt["summary"];
  requested: Receipt["requested"];
  note: string | null;
  previous_sha256: string | null;
  traffic?: TrafficSummary | null;
}

export interface Instance {
  instance_id: string;
  service: string;
  url: string;
  guards: { name: string; flag: string }[];
  last_seen: number;
  registered_at: number;
  heartbeat_age_ms: number;
  heartbeat_stale: boolean;
  credential_id: string | null;
  sdk: { name: string; version?: string } | null;
}

export interface WatchFlag {
  verdict?: VStatus; requested?: boolean | null; checked_at?: number; check_ms?: number; checks?: number;
  since?: number; last_receipt?: string; error?: string | null;
  last_change?: { at: number; what: string; receipt: string };
  traffic?: TrafficSummary;
}
export interface WatchStatus {
  enabled: boolean; running: boolean; paused: boolean; started_at: number | null;
  every_ms: number; proof_every_ms: number; last_error: string | null; flags: Record<string, WatchFlag>;
  last_check_at?: number | null; gaps?: Gap[]; gap_before_start?: (Gap & { clean_shutdown: boolean }) | null; sessions?: number;
}

export interface Incident {
  status: "running" | "done" | "error";
  incident_id?: string;
  verdict?: VStatus;
  kill_at?: number;
  time_to_verified_ms?: number | null;
  sweeps: { id: string; verdict: VStatus }[];
  error?: string;
}

/** The workspace every request is scoped to (X-Jetvo-Workspace). Set by the workspace switcher. */
let currentWs = localStorage.getItem("jetvo.ws") || "default";
export const getWorkspace = () => currentWs;
export function setWorkspace(ws: string) { currentWs = ws; localStorage.setItem("jetvo.ws", ws); }

async function j<T>(url: string, init?: RequestInit): Promise<T> {
  // X-Jetvo-CSRF: a cross-site page cannot set custom headers, so state-changing calls must come from this app.
  const r = await fetch(url, { credentials: "same-origin", ...init, headers: { "content-type": "application/json", "x-jetvo-csrf": "1", "x-jetvo-workspace": currentWs, ...(init?.headers ?? {}) } });
  if (r.status === 401 && !url.startsWith("/api/auth/")) window.dispatchEvent(new Event("jetvo:signed-out"));
  if (!r.ok) {
    const t = await r.text();
    let msg = t;
    try { msg = JSON.parse(t).detail ?? t; } catch { /* plain text */ }
    throw new Error(`${r.status} ${typeof msg === "string" ? msg : JSON.stringify(msg)}`);
  }
  return r.json();
}

export type Role = "viewer" | "operator" | "admin" | "owner";
export interface WorkspaceRef { workspace: string; name: string; role: Role }
export interface Me { user: string; kind: string; auth: boolean; superuser?: boolean; two_factor?: boolean; workspaces?: WorkspaceRef[] }
export const RANK: Record<Role, number> = { viewer: 0, operator: 1, admin: 2, owner: 3 };
export const can = (role: Role | undefined, need: Role) => role != null && RANK[role] >= RANK[need];

export interface FlagsmithPublic {
  url: string | null; project?: number | null; project_name?: string | null; environment_key?: string | null;
  environment_name?: string | null; token_type?: string; token?: string | null; connected_at?: number | null;
  connected_by?: string | null; source?: string;
}
export interface WorkspaceInfo {
  id: string; name: string; role: Role; default: boolean; created_at: number | null; configured: boolean;
  problem: string | null; flagsmith: FlagsmithPublic | null; watch: { every_ms: number; proof_every_ms: number };
  cooldown_ms: number | null; channels: Notifications["channels"]; emails: string[]; smtp_relay: boolean;
  channels_source: string; drills: boolean;
}
export interface FlagRow {
  criticality: string; unknown_state: string; max_propagation_ms: number; protected_operations: string[];
  allowed_operations: string[]; services: string[] | null; max_staleness_ms: number; editable: boolean; source: string;
}
export interface Member { id: string; email: string; name: string | null; role: Role; created_at: number }
export interface Invite { email: string; role: Role; created_at: number; expires_at: number; created_by: string }
export interface FlagsmithProbe {
  ok: boolean; latency_ms: number; projects: { id: number; name: string }[];
  environments?: { name: string; api_key: string }[]; features?: { id: number; name: string }[];
}
export interface OverviewFlag {
  verdict?: VStatus; requested?: boolean | null; checked_at?: number; since?: number; error?: string | null;
  summary?: Receipt["summary"]; last_change?: { at: number; what: string; receipt: string }; traffic?: TrafficSummary;
  check_ms?: number; last_receipt?: string;
}
export interface Overview {
  workspace: { id: string; name: string; configured: boolean; problem: string | null };
  watch: { running: boolean; enabled: boolean; every_ms: number; last_check_at: number | null; last_error: string | null;
    paused: boolean; gaps: number; started_at: number | null; gap_before_start: (Gap & { clean_shutdown: boolean }) | null };
  flags: Record<string, OverviewFlag>;
  instances: { total: number; beating: number; services: string[]; sdks: string[] };
  receipts_24h: Partial<Record<VStatus, number>>;
  alerts_24h: { incidents: number; delivered: number; failed: number };
  recent_incidents: Delivery[];
  sources: Record<string, string>;
  collected_at: number;
}
export interface ChainReport {
  checked: number; tampered: string[]; dangling: string[]; forks: { after: string | null; receipts: string[] }[];
  reachable_from_head: number; valid: boolean; linear: boolean; head: string | null;
}
export interface Credential {
  id: string; service: string; label: string; created_at: number; expires_at: number | null;
  revoked_at: number | null; last_used_at: number | null; active: boolean; instances: number;
}
export interface NewCredential { id: string; service: string; label: string; token: string; replaces?: string }
export interface Delivery {
  id: number; at: number; event: string; flag: string | null; channel: string; target: string;
  ok: boolean; error: string | null; receipt: string | null; subject: string | null;
}
export interface Notifications { enabled: boolean; channels: { type: string; target: string; via?: string }[]; events: string[]; cooldown_ms?: number | null; deliveries: Delivery[] }
export interface AuditRow { id: number; at: number; actor: string; action: string; target: string | null; detail: string | null; ip: string | null }
export interface Gap { from: number; to: number; ms: number }

export const api = {
  me: () => j<Me>("/api/auth/me"),
  options: () => j<{ signup: boolean; auth: boolean }>("/api/auth/options"),
  signup: (b: { email: string; password: string; name: string; workspace: string }) =>
    j<{ ok: boolean; workspace: string }>("/api/auth/signup", { method: "POST", body: JSON.stringify(b) }),
  inviteInfo: (token: string) => j<{ email: string; role: Role; workspace: string; existing_account: boolean }>(`/api/auth/invite?token=${encodeURIComponent(token)}`),
  accept: (token: string, password: string, name: string) =>
    j<{ ok: boolean; workspace: string }>("/api/auth/accept", { method: "POST", body: JSON.stringify({ token, password, name }) }),
  changePassword: (current: string, next: string) => j("/api/auth/password", { method: "POST", body: JSON.stringify({ current, new: next }) }),
  workspaces: () => j<WorkspaceRef[]>("/api/workspaces"),
  createWorkspace: (name: string) => j<{ id: string; name: string }>("/api/workspaces", { method: "POST", body: JSON.stringify({ name }) }),
  workspace: () => j<WorkspaceInfo>("/api/workspace"),
  patchWorkspace: (b: Partial<{ name: string; every_ms: number; proof_every_ms: number; cooldown_ms: number }>) =>
    j("/api/workspace", { method: "PATCH", body: JSON.stringify(b) }),
  deleteWorkspace: () => j("/api/workspace", { method: "DELETE" }),
  testFlagsmith: (b: { url: string; token?: string; token_type: string; project?: number }) =>
    j<FlagsmithProbe>("/api/workspace/flagsmith/test", { method: "POST", body: JSON.stringify(b) }),
  connectFlagsmith: (b: { url: string; token?: string; token_type: string; project: number; environment_key: string }) =>
    j<{ ok: boolean; flagsmith: FlagsmithPublic }>("/api/workspace/flagsmith", { method: "PUT", body: JSON.stringify(b) }),
  flags: () => j<Record<string, FlagRow>>("/api/workspace/flags"),
  putFlag: (name: string, b: Partial<FlagRow>) => j(`/api/workspace/flags/${encodeURIComponent(name)}`, { method: "PUT", body: JSON.stringify(b) }),
  deleteFlag: (name: string) => j(`/api/workspace/flags/${encodeURIComponent(name)}`, { method: "DELETE" }),
  putChannels: (b: { emails: string[]; webhooks_add: string[]; webhooks_remove: number[]; use_install_defaults?: boolean }) =>
    j("/api/workspace/channels", { method: "PUT", body: JSON.stringify(b) }),
  members: () => j<{ members: Member[]; invites: Invite[]; roles: Role[] }>("/api/workspace/members"),
  invite: (email: string, role: Role) => j<{ link: string; emailed: boolean | null }>("/api/workspace/invites", { method: "POST", body: JSON.stringify({ email, role }) }),
  setRole: (uid: string, role: Role) => j(`/api/workspace/members/${uid}`, { method: "PATCH", body: JSON.stringify({ role }) }),
  removeMember: (uid: string) => j(`/api/workspace/members/${uid}`, { method: "DELETE" }),
  overview: () => j<Overview>("/api/overview"),
  chainCheck: () => j<ChainReport>("/api/chain/check"),
  sweepsFiltered: (q: { flag?: string; verdict?: string; before?: number; limit?: number }) =>
    j<SweepSummary[]>("/api/sweeps?" + new URLSearchParams(Object.entries(q).filter(([, v]) => v != null && v !== "").map(([k, v]) => [k, String(v)]))),
  login: (user: string, password: string, otp?: string) =>
    j<{ ok: boolean }>("/api/auth/login", { method: "POST", body: JSON.stringify({ user, password, otp: otp || null }) }),
  otpSetup: () => j<{ secret: string; otpauth_uri: string; expires_in_s: number }>("/api/auth/2fa/setup", { method: "POST" }),
  otpEnable: (code: string) => j<{ ok: boolean }>("/api/auth/2fa/enable", { method: "POST", body: JSON.stringify({ code }) }),
  otpDisable: (code: string, password: string) =>
    j<{ ok: boolean }>("/api/auth/2fa/disable", { method: "POST", body: JSON.stringify({ code, password }) }),
  logout: () => j("/api/auth/logout", { method: "POST" }),
  credentials: () => j<Credential[]>("/api/credentials"),
  createCredential: (service: string, label: string) =>
    j<NewCredential>("/api/credentials", { method: "POST", body: JSON.stringify({ service, label }) }),
  rotateCredential: (id: string, grace_seconds: number) =>
    j<NewCredential>(`/api/credentials/${id}/rotate`, { method: "POST", body: JSON.stringify({ grace_seconds }) }),
  revokeCredential: (id: string) => j(`/api/credentials/${id}`, { method: "DELETE" }),
  notifications: () => j<Notifications>("/api/notifications"),
  testAlert: () => j<{ results: Delivery[] }>("/api/notifications/test", { method: "POST" }),
  audit: () => j<AuditRow[]>("/api/audit"),
  config: () => j<Config>("/api/config"),
  status: () => j<Status>("/api/status"),
  current: () => j<LiveRun | null>("/api/drills/current"),
  runs: () => j<RunSummary[]>("/api/runs"),
  run: (id: string) => j<Run>(`/api/runs/${id}`),
  startDrill: (flag: string, scenarios?: string[]) =>
    j<{ id: string }>("/api/drills", { method: "POST", body: JSON.stringify({ flag, scenarios }) }),
  toggle: (flag: string, enabled: boolean) =>
    j(`/api/flags/${flag}`, { method: "POST", body: JSON.stringify({ enabled }) }),
  registry: () => j<Instance[]>("/api/registry"),
  resync: (id: string) => j<{ resynced: boolean }>(`/api/instances/${id}/resync`, { method: "POST" }),
  forget: (id: string) => j(`/api/registry/${id}`, { method: "DELETE" }),
  sweepNow: (flag: string) => j<{ receipt: Receipt }>("/api/verify", { method: "POST", body: JSON.stringify({ flag }) }),
  killAndVerify: (flag: string) => j("/api/verify", { method: "POST", body: JSON.stringify({ flag, kill: true }) }),
  incident: () => j<Incident | null>("/api/verify/current"),
  watch: () => j<WatchStatus>("/api/watch"),
  sweeps: () => j<SweepSummary[]>("/api/sweeps"),
  sweep: (id: string) => j<Receipt>(`/api/sweeps/${id}`),
  check: (id: string) => j<{ valid: boolean; sha256_valid: boolean; hmac_valid?: boolean }>(`/api/sweeps/${id}/check`),
};

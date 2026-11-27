export type Verdict = "pass" | "fail" | "error";

export interface ServiceResult {
  verdict: "pass" | "fail";
  propagation_ms: number | null;
  stop_ms: number;
  leaked_executions: number;
  executions_after_kill: number;
  per_operation_after_kill: Record<string, number>;
  allowed_after_kill: Record<string, number>;
  still_running: boolean;
  sources_seen: string[];
  finding: string;
  recommendation: string;
}

export interface Sample {
  t: number;
  services: Record<string, { reachable: boolean; enabled?: boolean | null; source?: string; protected?: number; allowed?: number }>;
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
}

export interface Receipt {
  id: string;
  incident_id: string | null;
  flag: string;
  created_at: number;
  verdict: VStatus;
  headline: string;
  scope: string;
  requested: { enabled: boolean | null; updated_at?: string; error?: string | null };
  policy: { max_staleness_ms: number };
  summary: { guards: number; instances: number; verified: number; failed: number; unknown: number };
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
}

export interface Instance {
  instance_id: string;
  service: string;
  url: string;
  guards: { name: string; flag: string }[];
  last_seen: number;
  heartbeat_age_ms: number;
  heartbeat_stale: boolean;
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

async function j<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, { headers: { "content-type": "application/json" }, ...init });
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
  return r.json();
}

export const api = {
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
  sweeps: () => j<SweepSummary[]>("/api/sweeps"),
  sweep: (id: string) => j<Receipt>(`/api/sweeps/${id}`),
};

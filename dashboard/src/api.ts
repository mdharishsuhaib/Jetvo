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
};

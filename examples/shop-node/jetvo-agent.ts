// Jetvo agent for Node.js / TypeScript: an independent implementation of docs/PROTOCOL.md (v1). No dependencies.
// Runs directly on Node >= 23.6 / 24 (native TypeScript type stripping, no build step).
//
//   const agent = new JetvoAgent({ service, jetvoUrl, selfUrl, appToken, decide });
//   const placeOrder = agent.guard("placeOrder", "payments_v2");
//   if (!placeOrder.allows()) { placeOrder.blocked(); /* refuse */ } else { placeOrder.executed(); /* side effect */ }
//   if (agent.handle(req, res)) return;     // serves /jetvo/* on your existing http server
//   agent.start();                          // register + heartbeat
//
// `decide(flag)` must be the SAME function your real requests use.

import { randomBytes, timingSafeEqual } from "node:crypto";
import type { IncomingMessage, ServerResponse } from "node:http";
import { hostname } from "node:os";

export const VERSION = "1.0.0";
const now = (): number => Date.now();

export type Source = "remote" | "local" | "fallback" | "stale";

export interface Decision {
  enabled: boolean;              // true = the protected operation would be ALLOWED
  source: Source;
  observedFlag: boolean | null;  // the flag value actually read; null = could not read one
  configAgeMs: number | null;    // age of the flag data used; null = unknown
  detail?: string;
}

export interface AgentOptions {
  service: string;
  jetvoUrl?: string;
  selfUrl?: string;
  appToken?: string;
  decide: (flag: string) => Decision;
  resync?: () => Promise<boolean> | boolean;
  heartbeatMs?: number;
  log?: Pick<Console, "info" | "warn">;
}

interface FlagView { enabled: boolean; source: Source; detail: string; observed_at: number; changed_at: number }

export class JetvoAgent {
  readonly service: string;
  readonly instanceId: string;
  readonly startedAt = now();
  readonly guards = new Map<string, Guard>();
  readonly flags: Record<string, FlagView> = {};
  registered = false;
  private jetvoUrl: string;
  private selfUrl: string;
  private appToken: string;
  private heartbeatMs: number;
  private probeKey: string | null = null;
  private lastError: string | null = null;
  private counts = new Map<string, number>();
  private events = new Map<string, number[]>();
  private log: Pick<Console, "info" | "warn">;
  readonly decide: (flag: string) => Decision;
  private resyncFn?: () => Promise<boolean> | boolean;

  constructor(o: AgentOptions) {
    if (!/^[A-Za-z0-9._-]+$/.test(o.service)) throw new Error("service must match [A-Za-z0-9._-]+");
    this.service = o.service;
    this.jetvoUrl = (o.jetvoUrl ?? "").replace(/\/+$/, "");
    this.selfUrl = o.selfUrl ?? "";
    this.appToken = o.appToken ?? "";
    this.decide = o.decide;
    this.resyncFn = o.resync;
    this.heartbeatMs = o.heartbeatMs ?? 5000;
    this.log = o.log ?? console;
    this.instanceId = `${o.service}-${hostname()}-${randomBytes(3).toString("hex")}`;
  }

  guard(name: string, flag: string): Guard {
    const g = new Guard(this, name, flag);
    this.guards.set(name, g);
    return g;
  }

  /** Count one REAL occurrence of `op` (never called by probes). */
  record(op: string): void {
    this.counts.set(op, (this.counts.get(op) ?? 0) + 1);
    const ev = this.events.get(op) ?? [];
    ev.push(now());
    if (ev.length > 20000) ev.splice(0, ev.length - 20000);
    this.events.set(op, ev);
  }

  count(op: string): number { return this.counts.get(op) ?? 0; }

  // ---- registration + heartbeat ------------------------------------------
  registration() {
    return {
      instance_id: this.instanceId, service: this.service, url: this.selfUrl,
      guards: [...this.guards.values()].map((g) => ({ name: g.name, flag: g.flag })),
      started_at: this.startedAt, sdk: { name: "jetvo-node", version: VERSION },
    };
  }

  async beat(): Promise<void> {
    try {
      const r = await fetch(`${this.jetvoUrl}/api/registry`, {
        method: "POST", signal: AbortSignal.timeout(3000),
        headers: { "content-type": "application/json", "x-jetvo-token": this.appToken },
        body: JSON.stringify(this.registration()),
      });
      if (!r.ok) throw new Error(`HTTP ${r.status} ${await r.text()}`);
      const body = (await r.json()) as { probe_key?: string; heartbeat_ms?: number };
      if (!this.registered) this.log.info(`[jetvo] registered ${this.instanceId} with ${this.jetvoUrl}`);
      this.probeKey = body.probe_key ?? this.probeKey;
      this.heartbeatMs = Math.max(1000, body.heartbeat_ms ?? this.heartbeatMs);
      this.registered = true;
      this.lastError = null;
    } catch (e) {
      // Jetvo being unreachable must never take the application down.
      if (this.registered || this.lastError !== String(e)) this.log.warn(`[jetvo] heartbeat failed: ${e}`);
      this.registered = false;
      this.lastError = String(e);
    }
  }

  start(): void {
    if (!this.jetvoUrl || !this.selfUrl) { this.log.warn("[jetvo] JETVO_URL / JETVO_SELF_URL not set: not registering"); return; }
    const loop = async () => { await this.beat(); setTimeout(loop, this.heartbeatMs).unref(); };
    void loop();
  }

  // ---- probe endpoints -------------------------------------------------------
  /** Only Jetvo, presenting the probe key it issued, may probe. The app credential is never a probe credential. */
  authorised(token: string | string[] | undefined): boolean {
    if (!this.probeKey || typeof token !== "string") return false;
    const a = Buffer.from(token), b = Buffer.from(this.probeKey);
    return a.length === b.length && timingSafeEqual(a, b);
  }

  dryRun(flag: string | null, nonce: string) {
    const guards = [];
    for (const g of this.guards.values()) {
      if (flag && g.flag !== flag) continue;
      const t0 = performance.now();
      const d = g.decision();                       // same path as real traffic; handler NOT invoked
      guards.push({
        guard: g.name, flag: g.flag, decision: d.enabled ? "allow" : "deny",
        enabled: d.enabled, observed_flag: d.observedFlag, source: d.source, detail: d.detail ?? "",
        config_age_ms: d.configAgeMs, eval_ms: +(performance.now() - t0).toFixed(3),
        traffic: { executed: this.count(g.name), blocked: this.count(`${g.name}.blocked`), since: this.startedAt },
      });
    }
    return { instance_id: this.instanceId, service: this.service, nonce, evaluated_at: now(), started_at: this.startedAt, guards };
  }

  snapshot(since: number | null) {
    const operations: Record<string, { count: number; errors: number; last_at: number | null; events: number[] }> = {};
    for (const [op, ev] of this.events) {
      operations[op] = { count: this.count(op), errors: 0, last_at: ev.at(-1) ?? null,
                         events: (since == null ? ev : ev.filter((t) => t >= since)).slice(-2000) };
    }
    return { service: this.service, now: now(), started_at: this.startedAt, flags: this.flags, operations };
  }

  /** Serve /jetvo/* on an existing node:http server. Returns true if the request was handled. */
  handle(req: IncomingMessage, res: ServerResponse): boolean {
    const url = new URL(req.url ?? "/", "http://x");
    if (!url.pathname.startsWith("/jetvo/")) return false;
    const send = (code: number, obj: unknown) => { res.writeHead(code, { "content-type": "application/json" }); res.end(JSON.stringify(obj)); };
    if (!this.authorised(req.headers["x-jetvo-token"])) { send(401, { detail: "bad Jetvo token" }); return true; }
    if (req.method === "GET" && url.pathname === "/jetvo/probe") {
      const s = url.searchParams.get("since");
      send(200, this.snapshot(s == null ? null : Number(s)));
      return true;
    }
    if (req.method === "POST" && (url.pathname === "/jetvo/guards/dry-run" || url.pathname === "/jetvo/refresh")) {
      let raw = "";
      req.on("data", (c: Buffer) => { raw += c; if (raw.length > 10_000) req.destroy(); });
      req.on("end", async () => {
        try {
          if (url.pathname === "/jetvo/refresh") {
            const ok = this.resyncFn ? await this.resyncFn() : false;
            return send(200, { instance_id: this.instanceId, resynced: !!ok, at: now() });
          }
          const body = JSON.parse(raw || "{}") as { flag?: string; nonce?: unknown };
          if (typeof body.nonce !== "string") return send(422, { detail: "nonce required" });
          send(200, this.dryRun(body.flag ?? null, body.nonce));
        } catch { send(400, { detail: "bad JSON" }); }
      });
      return true;
    }
    send(404, { detail: "not found" });
    return true;
  }
}

export class Guard {
  readonly agent: JetvoAgent;
  readonly name: string;
  readonly flag: string;

  constructor(agent: JetvoAgent, name: string, flag: string) { this.agent = agent; this.name = name; this.flag = flag; }

  decision(): Decision {
    try {
      return this.agent.decide(this.flag);
    } catch (e) {
      // kill switches fail closed: an unknown state means "do not run"
      return { enabled: false, source: "fallback", observedFlag: null, configAgeMs: null, detail: `decide() threw: ${e}` };
    }
  }

  /** The real decision for a real request. */
  allows(): boolean {
    const d = this.decision();
    const prev = this.agent.flags[this.flag];
    this.agent.flags[this.flag] = { enabled: d.enabled, source: d.source, detail: d.detail ?? "", observed_at: now(),
      changed_at: prev && prev.enabled === d.enabled ? prev.changed_at : now() };
    return d.enabled;
  }

  executed(): void { this.agent.record(this.name); }
  blocked(): void { this.agent.record(`${this.name}.blocked`); }
}

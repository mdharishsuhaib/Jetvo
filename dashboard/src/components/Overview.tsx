import type { Credential, Instance, Overview as OverviewData, VStatus, WorkspaceInfo } from "../api";
import { Glyph, fmtAge, onOff } from "./ui";

type Go = (tab: string) => void;
const when = (t: number | null | undefined) => (t ? new Date(t).toLocaleString() : "—");

/** Onboarding: each step is ticked by real evidence (a stored connection, a credential, a heartbeat), never by clicking. */
function Onboarding({ ws, data, creds, registry, go }: {
  ws: WorkspaceInfo | null; data: OverviewData | null; creds: Credential[] | null; registry: Instance[] | null; go: Go;
}) {
  const flags = Object.keys(data?.flags ?? {});
  const beating = (registry ?? []).some((i) => !i.heartbeat_stale);
  const verified = Object.values(data?.flags ?? {}).some((f) => f.verdict === "VERIFIED");
  const steps: { done: boolean; title: string; body: string; tab: string; cta: string }[] = [
    { done: !!ws?.configured, title: "Connect your Flagsmith", tab: "settings", cta: "Connect",
      body: "Self-hosted or SaaS. Jetvo reads the kill-switch state through the Admin API; the token is encrypted at rest and never sent back to a browser." },
    { done: flags.length > 0, title: "Choose the kill-switch flags", tab: "flags", cta: "Add a flag",
      body: "Pick existing features and say which operations they must stop. Nothing changes in Flagsmith." },
    { done: (creds ?? []).some((c) => c.active), title: "Give each application a credential", tab: "apps", cta: "Create credential",
      body: "One per service, shown once, stored as a SHA-256, rotatable and revocable. No migration of your app or its data." },
    { done: beating, title: "Guard the real execution points", tab: "apps", cta: "Integration snippets",
      body: "Python SDK, the Node/TypeScript agent, or any language via the documented HTTP protocol. This ticks on the first real heartbeat." },
    { done: (ws?.channels.length ?? 0) > 0, title: "Tell Jetvo who to alert", tab: "notifications", cta: "Add channels",
      body: "Email and webhooks (Slack, Discord, generic). Alerts fire only on observed changes." },
    { done: verified, title: "First VERIFIED with the switch OFF", tab: "verify", cta: "Verify",
      body: "Registration alone proves nothing. A guard must answer a dry-run probe with fresh OFF data while the switch is engaged." },
  ];
  const left = steps.filter((s) => !s.done).length;
  if (left === 0) return null;
  return (
    <section className="block-sec">
      <div className="sec-head">
        <div>
          <div className="eyebrow">Connect your application · {steps.length - left} of {steps.length} done</div>
          <h2 className="h-xl">Set up this workspace</h2>
        </div>
        <p className="muted small">Every tick below is evidence Jetvo has actually seen. Nothing is marked done because you clicked through.</p>
      </div>
      <ol className="onboard">
        {steps.map((s, i) => (
          <li key={s.title} className={`panel onboard-step ${s.done ? "is-done" : ""}`}>
            <span className="rail-n mono">{String(i + 1).padStart(2, "0")}</span>
            <strong>{s.done ? "✓ " : ""}{s.title}</strong>
            <p className="muted small">{s.body}</p>
            {!s.done && <button className="btn btn--quiet" onClick={() => go(s.tab)}>{s.cta} →</button>}
          </li>
        ))}
      </ol>
    </section>
  );
}

export default function Overview({ data, ws, creds, registry, go }: {
  data: OverviewData | null; ws: WorkspaceInfo | null; creds: Credential[] | null; registry: Instance[] | null; go: Go;
}) {
  if (!data) return <p className="muted">Loading overview…</p>;
  const flags = Object.entries(data.flags);
  const r24 = data.receipts_24h;
  const watchAge = data.watch.last_check_at ? Date.now() - data.watch.last_check_at : null;
  return (
    <div className="overview">
      <Onboarding ws={ws} data={data} creds={creds} registry={registry} go={go} />

      <section className="block-sec">
        <div className="sec-head">
          <div>
            <div className="eyebrow">Overview · {data.workspace.name}</div>
            <h2 className="h-xl">Is every kill switch enforced right now?</h2>
          </div>
          <p className="muted small">Collected {when(data.collected_at)}. Verdicts come from Jetvo’s own dry-run probes; requested state from the Flagsmith admin API; traffic from counters the guards report about real requests.</p>
        </div>
        {data.workspace.problem && <p className="gap-note">{data.workspace.problem}. Nothing in this workspace is being verified yet.</p>}

        <div className="kpis">
          <div className="panel kpi">
            <span className="eyebrow">watch</span>
            <strong className={data.watch.running ? "s-VERIFIED" : "s-UNKNOWN"}>{data.watch.running ? (data.watch.paused ? "paused" : "live") : data.workspace.configured ? "stopped" : "not started"}</strong>
            <span className="muted small">every {fmtAge(data.watch.every_ms)} · last check {watchAge == null ? "never" : `${fmtAge(watchAge)} ago`}</span>
            {data.watch.last_error && <span className="s-UNKNOWN small">{data.watch.last_error}</span>}
          </div>
          <div className="panel kpi">
            <span className="eyebrow">runtime instances</span>
            <strong>{data.instances.beating}<span className="muted"> / {data.instances.total} beating</span></strong>
            <span className="muted small">{data.instances.services.length} service(s) · {data.instances.sdks.join(", ") || "no SDK yet"}</span>
          </div>
          <div className="panel kpi">
            <span className="eyebrow">receipts · 24 h</span>
            <strong><span className="s-VERIFIED">{r24.VERIFIED ?? 0}</span> · <span className="s-FAILED">{r24.FAILED ?? 0}</span> · <span className="s-UNKNOWN">{r24.UNKNOWN ?? 0}</span></strong>
            <span className="muted small">verified · failed · unknown, sealed on change + periodic proof</span>
          </div>
          <div className="panel kpi">
            <span className="eyebrow">alerts · 24 h</span>
            <strong>{data.alerts_24h.incidents}<span className="muted"> incidents</span></strong>
            <span className={`small ${data.alerts_24h.failed ? "s-UNKNOWN" : "muted"}`}>{data.alerts_24h.delivered} delivered · {data.alerts_24h.failed} not delivered</span>
          </div>
          <div className="panel kpi">
            <span className="eyebrow">monitoring gaps</span>
            <strong className={data.watch.gaps ? "s-UNKNOWN" : "s-VERIFIED"}>{data.watch.gaps}</strong>
            <span className="muted small">windows when Jetvo itself was not watching</span>
          </div>
        </div>
      </section>

      <section className="block-sec">
        <h3>Kill switches</h3>
        {flags.length === 0 && <p className="panel muted">No kill-switch flag configured in this workspace yet.</p>}
        <table className="history">
          <thead><tr><th>Flag</th><th>Flagsmith</th><th>Verdict</th><th>Guards</th><th>Real traffic since last check</th><th>Last change</th><th>Checked</th></tr></thead>
          <tbody>
            {flags.map(([name, f]) => {
              const t = f.traffic;
              return (
                <tr key={name}>
                  <td className="mono">{name}</td>
                  <td className="mono">{onOff(f.requested)}</td>
                  <td>{f.verdict ? <span className={`s-${f.verdict} mono small inline-status`}><Glyph status={f.verdict as VStatus} size={12} /> {f.verdict}</span> : <span className="muted small">{f.error ?? "not checked yet"}</span>}</td>
                  <td className="mono small">{f.summary ? `${f.summary.verified}✓ ${f.summary.failed}✗ ${f.summary.unknown}?` : "—"}</td>
                  <td className="small">{!t ? "—" : t.guards_reporting === 0 ? <span className="s-UNKNOWN">no telemetry (not zero traffic)</span>
                    : <><span className="mono">{t.executed_since_last ?? "—"}</span> ran · <span className="mono">{t.blocked_since_last ?? "—"}</span> blocked{t.guards_silent ? <span className="muted"> · {t.guards_silent} guard(s) silent</span> : null}</>}</td>
                  <td className="small muted">{f.last_change ? `${f.last_change.what} · ${when(f.last_change.at)}` : "—"}</td>
                  <td className="small muted">{f.checked_at ? `${fmtAge(Date.now() - f.checked_at)} ago` : "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </section>

      <section className="block-sec">
        <div className="sec-head"><h3>Recent incidents</h3><button className="btn btn--quiet" onClick={() => go("incidents")}>Incident history →</button></div>
        {data.recent_incidents.length === 0 ? <p className="muted small">No incident observed in this workspace.</p> : (
          <table className="history">
            <thead><tr><th>When</th><th>Event</th><th>Flag</th><th>Alert</th></tr></thead>
            <tbody>{data.recent_incidents.map((d) => (
              <tr key={d.id}><td className="small muted">{when(d.at)}</td><td className="mono small">{d.event}</td><td className="mono small">{d.flag ?? "—"}</td>
                <td className="small">{d.ok ? "delivered" : d.channel === "none" ? "no channel" : "failed"} · {d.channel}</td></tr>
            ))}</tbody>
          </table>
        )}
      </section>

      <section className="block-sec">
        <h3>Where these numbers come from</h3>
        <ul className="sources small">
          {Object.entries(data.sources).map(([k, v]) => <li key={k}><span className="mono">{k}</span> <span className="muted">— {v}</span></li>)}
        </ul>
      </section>
    </div>
  );
}

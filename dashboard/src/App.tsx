import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, can, getWorkspace, setWorkspace, type AuditRow, type Config, type Credential, type FlagRow, type Incident, type Instance, type LiveRun, type Me, type Notifications as Notes, type Overview as OverviewData, type Receipt, type Run, type RunSummary, type Status, type SweepSummary, type WatchStatus, type WorkspaceInfo } from "./api";
import LatticeLoader from "./components/reactbits/LatticeLoader/LatticeLoader";
import ScenarioCard from "./components/ScenarioCard";
import VerifyPanel from "./components/VerifyPanel";
import Login from "./components/Login";
import Applications from "./components/Applications";
import Incidents from "./components/Incidents";
import Overview from "./components/Overview";
import Instances from "./components/Instances";
import Flags from "./components/Flags";
import Traffic, { type TrafficPoint } from "./components/Traffic";
import Evidence from "./components/Evidence";
import Notifications from "./components/Notifications";
import Settings from "./components/Settings";

function usePoll<T>(fn: () => Promise<T>, ms: number, deps: unknown[] = [], on = true) {
  const [data, setData] = useState<T | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!on) return;
    let alive = true;
    const run = () => fn().then((d) => alive && setData(d)).catch(() => {});
    run();
    const id = setInterval(run, ms);
    return () => { alive = false; clearInterval(id); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, on, tick]);
  return [data, () => setTick((t) => t + 1)] as const;
}

function Mark() {
  // J-Gate Key: a lockout plate with a J-shaped gate cut through it. The bar at the top is the ON stop; the green
  // lever sits locked in the OFF notch. The bottom edge is cut like a key, with depths taken from
  // SHA-256("Jetvo · Don't just switch it off. Prove it's off.") = 669d5750... - Jetvo's own fingerprint.
  // Static raster (design/logo-mark.svg -> public/logo-mark.webp via scripts/render-logos.mjs): fixed size, so it
  // never re-renders, re-masks or shifts layout on reload.
  return <img src="/logo-mark.webp" width={30} height={34} alt="" aria-hidden className="mark" decoding="sync" draggable={false} />;
}

type Tab = "overview" | "apps" | "instances" | "flags" | "verify" | "traffic" | "incidents" | "evidence" | "notifications" | "drills" | "settings";
const TABS: [Tab, string][] = [["overview", "Overview"], ["apps", "Applications"], ["instances", "Instances"], ["flags", "Flags"],
  ["verify", "Verify"], ["traffic", "Traffic"], ["incidents", "Incidents"], ["evidence", "Evidence"], ["notifications", "Alerts"],
  ["drills", "Drills"], ["settings", "Settings"]];

export default function App() {
  const [me, setMe] = useState<Me | null | undefined>(undefined);
  const check = useCallback(() => {
    api.me().then((m) => {
      // keep the selected workspace only if this user can still see it
      const list = m.workspaces ?? [];
      if (list.length && !list.some((w) => w.workspace === getWorkspace())) setWorkspace(list[0].workspace);
      setMe(m);
    }).catch(() => setMe(null));
  }, []);
  useEffect(() => {
    check();
    const out = () => setMe(null);
    window.addEventListener("jetvo:signed-out", out);
    return () => window.removeEventListener("jetvo:signed-out", out);
  }, [check]);
  if (me === undefined) return null;
  if (me === null || new URLSearchParams(location.search).get("invite")) return <Login onDone={check} />;
  // remount the whole console on workspace switch: no state from one workspace can leak into another
  return <Console key={getWorkspace()} me={me} onSignOut={() => { api.logout().finally(() => setMe(null)); }} onSwitch={check} />;
}

function Console({ me, onSignOut, onSwitch }: { me: Me; onSignOut: () => void; onSwitch: () => void }) {
  const [config, setConfig] = useState<Config | null>(null);
  const [flag, setFlag] = useState<string>("");
  const [selected, setSelected] = useState<Run | null>(null);
  const [err, setErr] = useState<string>("");
  const [tab, setTab] = useState<Tab>(() => (localStorage.getItem("jetvo.tab") as Tab) || "overview");
  useEffect(() => { localStorage.setItem("jetvo.tab", tab); }, [tab]);
  const [wsInfo, reloadWs] = usePoll<WorkspaceInfo>(api.workspace, 10000);
  const role = wsInfo?.role;
  const [status] = usePoll<Status>(api.status, 1500, [], tab !== "settings");
  const [live] = usePoll<LiveRun | null>(api.current, 600, [], tab === "drills");
  const [runs] = usePoll<RunSummary[]>(api.runs, 4000, [], tab === "drills");
  const [sweeps] = usePoll<SweepSummary[]>(api.sweeps, 1200, [], tab === "verify" || tab === "apps" || tab === "traffic");
  const [registry, reloadRegistry] = usePoll<Instance[]>(api.registry, 2000);
  const [incident] = usePoll<Incident | null>(api.incident, 700, [], tab === "verify");
  const [watch] = usePoll<WatchStatus>(api.watch, 1000);
  const [credentials, reloadCreds] = usePoll<Credential[]>(api.credentials, 5000, [], tab === "apps" || tab === "overview");
  const [notifications, reloadNotes] = usePoll<Notes>(api.notifications, 3000, [], tab === "incidents" || tab === "notifications");
  const [audit, reloadAudit] = usePoll<AuditRow[]>(api.audit, 5000, [], tab === "incidents");
  const [overview] = usePoll<OverviewData>(api.overview, 3000, [], tab === "overview");
  const [flagRows, reloadFlags] = usePoll<Record<string, FlagRow>>(api.flags, 10000, [], tab === "flags");
  const latestId = sweeps?.find((s) => s.flag === flag)?.id;
  const [latest, setLatest] = useState<Receipt | null>(null);
  useEffect(() => { if (latestId && (tab === "apps" || tab === "traffic")) api.sweep(latestId).then(setLatest).catch(() => {}); }, [latestId, tab]);
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(id); }, []);

  const loadConfig = useCallback(() => {
    api.config().then((c) => { setConfig(c); setFlag((f) => (f && c.flags[f] ? f : Object.keys(c.flags)[0] ?? "")); }).catch((e) => setErr(String(e)));
  }, []);
  useEffect(() => { loadConfig(); }, [loadConfig]);

  // Real-traffic series: one point per real watch check, taken from the watch's own state (never interpolated).
  const series = useRef<TrafficPoint[]>([]);
  const wfNow = watch?.flags[flag];
  useEffect(() => {
    const t = wfNow?.traffic, at = wfNow?.checked_at;
    if (!t || !at || series.current.at(-1)?.t === at) return;
    series.current = [...series.current.slice(-200), { t: at, executed: t.executed_since_last, blocked: t.blocked_since_last, reporting: t.guards_reporting, silent: t.guards_silent }];
  }, [wfNow?.checked_at, wfNow?.traffic]);
  useEffect(() => { series.current = []; }, [flag]);

  const running = live?.status === "running";
  const policy = config?.flags[flag];
  const services = useMemo(() => Object.keys(config?.services ?? {}), [config]);
  const fOn = status?.flags[flag];
  const beating = (registry ?? []).filter((i) => !i.heartbeat_stale).length;
  const flagsmithUrl = config?.flagsmith_url.replace("flagsmith:", "localhost:");
  const wf = watch?.flags[flag];
  const checkedAgo = wf?.checked_at ? Math.max(0, Math.round((now - wf.checked_at) / 1000)) : null;
  // Honest liveness: if the last real check is older than 3 cadences, say the watch is late.
  const late = watch && checkedAgo != null && checkedAgo * 1000 > watch.every_ms * 3;
  const watchState = !watch ? "…" : !watch.enabled ? "off" : !watch.running ? "stopped"
    : watch.paused ? "paused" : watch.last_error || wf?.error ? "error" : late ? "late" : "live";
  const tabs = TABS.filter(([id]) => id !== "drills" || wsInfo?.drills);
  const workspaces = me.workspaces ?? [];

  function switchTo(ws: string) {
    if (ws === "__new") {
      const name = prompt("Name of the new workspace (company, team or environment)");
      if (name?.trim()) api.createWorkspace(name.trim()).then((w) => { setWorkspace(w.id); localStorage.setItem("jetvo.tab", "overview"); onSwitch(); }).catch((e) => alert(String(e)));
      return;
    }
    setWorkspace(ws); onSwitch();
  }

  async function start() {
    setErr(""); setSelected(null);
    try { await api.startDrill(flag); } catch (e) { setErr(String(e)); }
  }

  return (
    <>
      <a className="skip" href="#main">Skip to verification</a>
      <header className="top">
        <div className="wrap top-in">
          <div className="brand">
            <Mark />
            <span className="word">Jetvo</span>
            {workspaces.length > 0 && (
              <select className="ws-switch" value={getWorkspace()} onChange={(e) => switchTo(e.target.value)} aria-label="Workspace">
                {workspaces.map((w) => <option key={w.workspace} value={w.workspace}>{w.name} · {w.role}</option>)}
                <option value="__new">+ new workspace…</option>
              </select>
            )}
          </div>
          <div className="who small">
            <span className="muted">{me.user}</span>
            {me.auth && <button className="linkish" onClick={onSignOut}>sign out</button>}
          </div>
        </div>
        <div className="wrap">
          <nav className="tabs tabs--row" aria-label="Views">
            {tabs.map(([id, label]) => (
              <button key={id} className={`tab ${tab === id ? "tab--on" : ""}`} aria-current={tab === id ? "page" : undefined} onClick={() => setTab(id)}>{label}</button>
            ))}
          </nav>
        </div>
        {/* System strip: the four facts an on-call engineer needs before touching anything. */}
        <div className="strip">
          <div className="wrap strip-in mono">
            <label className="strip-cell">
              <span className="strip-k">flag</span>
              {config ? (
                <select value={flag} onChange={(e) => setFlag(e.target.value)} disabled={running} aria-label="Kill-switch flag">
                  {Object.keys(config.flags).map((f) => <option key={f}>{f}</option>)}
                </select>
              ) : <span>…</span>}
            </label>
            <div className="strip-cell">
              <span className="strip-k">flagsmith</span>
              <span className={`lamp ${fOn ? "lamp--on" : fOn === false ? "lamp--off" : ""}`} aria-hidden />
              <strong>{fOn == null ? "…" : fOn ? "ON" : "OFF"}</strong>
              {fOn != null && !running && incident?.status !== "running" && can(role, "operator") && (
                <button className="linkish" onClick={() => api.toggle(flag, !fOn)}>{fOn ? "switch off" : "re-enable"}</button>
              )}
            </div>
            <div className="strip-cell">
              <span className="strip-k">guards</span>
              <strong>{registry?.length ?? "…"}</strong><span className="muted">registered · {beating} beating</span>
            </div>
            <div className="strip-cell" title={watch?.last_error ?? wf?.error ?? wf?.last_change?.what ?? ""}>
              <span className="strip-k">watch 24/7</span>
              <span className={`lamp lamp--watch-${watchState}`} aria-hidden />
              <strong>{watchState}</strong>
              <span className="muted">
                {watchState === "paused" ? "incident or drill sweeping"
                  : checkedAgo != null ? `checked ${checkedAgo}s ago · ${wf?.checks ?? 0} checks` : "no check yet"}
              </span>
            </div>
            <div className="strip-cell" title={wf?.traffic?.note ?? ""}>
              <span className="strip-k">real traffic</span>
              {!wf?.traffic ? <span className="muted">…</span>
                : wf.traffic.guards_reporting === 0 ? <span className="s-UNKNOWN">no telemetry</span>
                : <><strong>{wf.traffic.executed_since_last ?? "—"}</strong><span className="muted">ran ·</span>
                    <strong>{wf.traffic.blocked_since_last ?? "—"}</strong><span className="muted">blocked since last check</span></>}
            </div>
            <div className="strip-cell">
              <span className="strip-k">scope</span><span className="muted">registered guards only</span>
            </div>
            {flagsmithUrl && <a className="strip-cell strip-link" href={flagsmithUrl} target="_blank" rel="noreferrer">self-hosted Flagsmith ↗</a>}
          </div>
        </div>
      </header>

      <main id="main" className="wrap">
        {status?.error && <p className="error" role="alert">{status.error}</p>}
        {watch?.gap_before_start && (
          <p className="gap-note" role="status">
            Jetvo was not monitoring for {Math.round(watch.gap_before_start.ms / 60000) || "<1"} min before this session
            ({new Date(watch.gap_before_start.from).toLocaleTimeString()} → {new Date(watch.gap_before_start.to).toLocaleTimeString()},
            {watch.gap_before_start.clean_shutdown ? " clean shutdown" : " stopped without a clean shutdown"}). Nothing was verified in that window; it is recorded on the audit chain.
          </p>
        )}

        {tab === "overview" && (
          <Overview data={overview} ws={wsInfo} creds={credentials} registry={registry} go={(t) => setTab(t as Tab)} />
        )}

        {tab === "verify" && !flag && <p className="panel muted">No kill-switch flag in this workspace yet. Add one under Flags.</p>}
        {tab === "verify" && flag && (
          <VerifyPanel flag={flag} flagsmithOn={fOn} sweeps={sweeps} registry={registry} incident={incident} />
        )}

        {tab === "apps" && (
          <Applications registry={registry} credentials={credentials} receipt={latest} flags={Object.keys(config?.flags ?? {})}
            onChanged={() => { reloadCreds(); reloadRegistry(); }} />
        )}

        {tab === "instances" && <Instances registry={registry} role={role} onChanged={reloadRegistry} />}

        {tab === "flags" && (
          <Flags flags={flagRows} status={status} role={role} isDefault={!!wsInfo?.default} onChanged={() => { reloadFlags(); loadConfig(); }} />
        )}

        {tab === "traffic" && <Traffic flag={flag} receipt={latest} series={series.current} />}

        {tab === "evidence" && <Evidence flags={Object.keys(config?.flags ?? {})} />}

        {tab === "notifications" && <Notifications notifications={notifications} ws={wsInfo} role={role} onChanged={() => { reloadNotes(); reloadWs(); }} />}

        {tab === "settings" && <Settings ws={wsInfo} me={me.user} onChanged={() => { reloadWs(); loadConfig(); }}
          onDeleted={() => { setWorkspace("default"); onSwitch(); }} />}

        {tab === "incidents" && (
          <Incidents notifications={notifications} audit={audit} watch={watch} onChanged={() => { reloadNotes(); reloadAudit(); }} />
        )}

        {tab === "drills" && (
          <div className="drills">
            <section className="drill-intro">
              <div>
                <div className="eyebrow">Chaos drill</div>
                <h2 className="h-xl">Does the switch still work when Flagsmith is unreachable?</h2>
                <p className="muted">Jetvo injects a fault between each service and Flagsmith (latency, refused, hanging), flips the flag OFF and
                  counts the side effects of <strong>real requests</strong> that still happen afterwards. Jetvo sends no requests itself:
                  run this while real traffic is flowing. A service that receives none is UNKNOWN, never proven.</p>
                {policy && (
                  <ul className="policy mono small">
                    <li><span className="muted">budget</span> {policy.max_propagation_ms} ms · <span className="muted">unknown state</span> {policy.unknown_state}</li>
                    <li><span className="muted">must stop</span> {policy.protected_operations.map((o) => <code key={o}>{o}</code>)}</li>
                    <li><span className="muted">should keep working</span> {policy.allowed_operations.map((o) => <code key={o}>{o}</code>)}</li>
                  </ul>
                )}
                <button className="btn btn--primary" onClick={start} disabled={running || !flag || !can(role, "operator")}>{running ? "Drill running…" : "Run the emergency drill"}</button>
                {err && <p className="error">{err}</p>}
              </div>
              <div className="panel">
                <div className="eyebrow">Services, live</div>
                {services.map((s) => {
                  const st = status?.services[s];
                  const fv = st?.flags?.[flag];
                  return (
                    <div key={s} className="svc-live">
                      <div className="svc-top">
                        <strong>{s}</strong>
                        <span className={`lamp ${st?.reachable ? "lamp--off" : "lamp--on"}`} title={st?.reachable ? "reachable" : "unreachable"} />
                      </div>
                      <div className="muted small mono">
                        sees {flag} = <strong className={fv?.enabled ? "t-failed" : "t-verified"}>{fv ? (fv.enabled ? "ON" : "OFF") : "?"}</strong>
                        {fv?.source && <> via {fv.source}</>}
                      </div>
                      <div className="rates">
                        {Object.entries(st?.rates ?? {}).map(([op, r]) => (
                          <span key={op} className={policy?.protected_operations.includes(op) ? (r > 0 ? "rate hot" : "rate") : "rate ok"}>
                            {op} {r.toFixed(1)}/s
                          </span>
                        ))}
                      </div>
                    </div>
                  );
                })}
              </div>
            </section>

            {live && !selected && (
              <section>
                <div className="run-head">
                  <h3>
                    Drill {live.id} ·{" "}
                    {live.status === "running"
                      ? <LatticeLoader label="RUNNING" pattern="orbit" color="#3ddc97" glow glowColor="#3ddc97"
                          cellSize={5} gap={2} fontSize={18} showTimer style={{ display: "inline-flex", verticalAlign: "middle" }} />
                      : <span className={`verdict-${live.status}`}>{live.status === "pass" ? "PROVEN" : live.status.toUpperCase()}</span>}
                  </h3>
                </div>
                {live.scenarios.map((sc) => {
                  const meta = config?.scenarios.find((s) => s.name === sc);
                  const l = live.live[sc];
                  return (
                    <ScenarioCard key={sc} title={meta?.title ?? sc} description={meta?.description ?? ""}
                      phase={l?.phase} fault={l?.fault} result={l?.result ?? null} samples={l?.samples ?? []}
                      services={services} budgetMs={policy?.max_propagation_ms ?? 5000} />
                  );
                })}
                {live.log.filter((e) => e.type === "error").map((e, i) => <p key={i} className="error">{e.message}</p>)}
              </section>
            )}

            {selected && (
              <section>
                <div className="run-head">
                  <h3>Report {selected.id} · <span className={`verdict-${selected.status}`}>{selected.status === "pass" ? "PROVEN" : selected.status.toUpperCase()}</span></h3>
                  <div>
                    <a className="btn btn--quiet" href={`/api/runs/${selected.id}/report.html`} target="_blank" rel="noreferrer">HTML report ↗</a>
                    <button className="btn btn--quiet" onClick={() => setSelected(null)}>Close</button>
                  </div>
                </div>
                {selected.scenarios.map((sc) => (
                  <ScenarioCard key={sc.name} title={sc.title} description={sc.description} fault={sc.fault}
                    result={sc} samples={sc.samples ?? []} services={selected.services} budgetMs={selected.policy.max_propagation_ms} />
                ))}
              </section>
            )}

            <section>
              <h3>Drill history</h3>
              <table className="history">
                <thead><tr><th>Run</th><th>Flag</th><th>Verdict</th><th>Scenarios</th><th /></tr></thead>
                <tbody>
                  {(runs ?? []).map((r) => (
                    <tr key={r.id}>
                      <td className="mono">{r.id}</td>
                      <td>{r.flag}</td>
                      <td><span className={`badge badge-${r.status}`}>{r.status}</span></td>
                      <td>{r.scenarios.map((s) => <span key={s.name} className={`pip pip-${s.status}`} title={`${s.name}: ${s.status}`} />)}</td>
                      <td><button className="btn btn--quiet" onClick={() => api.run(r.id).then(setSelected)}>Open</button></td>
                    </tr>
                  ))}
                  {runs && runs.length === 0 && <tr><td colSpan={5} className="muted">No drills yet.</td></tr>}
                </tbody>
              </table>
            </section>
          </div>
        )}
      </main>
      <footer className="wrap foot muted small">
        <span>Jetvo · open source · built on self-hosted Flagsmith</span>
        <span>Verifies registered, instrumented guards. Uninstrumented code paths are outside its scope.</span>
      </footer>
    </>
  );
}

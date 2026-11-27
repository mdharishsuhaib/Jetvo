import { useEffect, useMemo, useState } from "react";
import { api, type Config, type LiveRun, type Run, type RunSummary, type Status } from "./api";
import Aurora from "./components/reactbits/Aurora/Aurora";
import SplitText from "./components/reactbits/SplitText/SplitText";
import ShinyText from "./components/reactbits/ShinyText/ShinyText";
import GradientText from "./components/reactbits/GradientText/GradientText";
import StarBorder from "./components/reactbits/StarBorder/StarBorder";
import DecryptedText from "./components/reactbits/DecryptedText/DecryptedText";
import SpotlightCard from "./components/reactbits/SpotlightCard/SpotlightCard";
import ScenarioCard from "./components/ScenarioCard";

function usePoll<T>(fn: () => Promise<T>, ms: number, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  useEffect(() => {
    let alive = true;
    const tick = () => fn().then((d) => alive && setData(d)).catch(() => {});
    tick();
    const id = setInterval(tick, ms);
    return () => { alive = false; clearInterval(id); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return data;
}

export default function App() {
  const [config, setConfig] = useState<Config | null>(null);
  const [flag, setFlag] = useState<string>("");
  const [selected, setSelected] = useState<Run | null>(null);
  const [err, setErr] = useState<string>("");
  const status = usePoll<Status>(api.status, 1500);
  const live = usePoll<LiveRun | null>(api.current, 600);
  const runs = usePoll<RunSummary[]>(api.runs, 4000);

  useEffect(() => {
    api.config().then((c) => { setConfig(c); setFlag(Object.keys(c.flags)[0] ?? ""); }).catch((e) => setErr(String(e)));
  }, []);

  const running = live?.status === "running";
  const policy = config?.flags[flag];
  const services = useMemo(() => Object.keys(config?.services ?? {}), [config]);

  async function start() {
    setErr(""); setSelected(null);
    try { await api.startDrill(flag); } catch (e) { setErr(String(e)); }
  }

  const view = selected ?? null;

  return (
    <>
      <div className="aurora-bg"><Aurora colorStops={["#4c1d95", "#16a34a", "#0ea5e9"]} amplitude={0.9} blend={0.6} speed={0.6} /></div>
      <main>
        <header>
          <div className="brand">
            <SplitText text="Jetvo" tag="h1" effect="rise" splitType="chars" delay={40} trigger="load" />
            <ShinyText text="jettison the danger · verify it's gone" speed={3} className="tagline" />
          </div>
          <a className="muted link" href={config?.flagsmith_url.replace("flagsmith:", "localhost:")} target="_blank" rel="noreferrer">self-hosted Flagsmith ↗</a>
        </header>

        <section className="hero">
          <h2>
            Your dashboard says <code>OFF</code>.{" "}
            <GradientText colors={["#f472b6", "#a78bfa", "#38bdf8"]} animationSpeed={6}>Did it actually stop?</GradientText>
          </h2>
          <p className="muted">
            Jetvo flips a Flagsmith kill switch under injected network faults and watches the real side effects in every service.
            Verdicts come from what your code <em>did</em>, not from what the flag shows.
          </p>
        </section>

        <section className="grid2">
          <SpotlightCard className="panel" spotlightColor="rgba(167,139,250,0.2)">
            <h3>Kill switch</h3>
            {config && (
              <select value={flag} onChange={(e) => setFlag(e.target.value)} disabled={running}>
                {Object.keys(config.flags).map((f) => <option key={f}>{f}</option>)}
              </select>
            )}
            {policy && (
              <ul className="policy">
                <li>budget <strong>{policy.max_propagation_ms} ms</strong> · unknown state <strong>{policy.unknown_state}</strong></li>
                <li>must stop: {policy.protected_operations.map((o) => <code key={o}>{o}</code>)}</li>
                <li>must keep working: {policy.allowed_operations.map((o) => <code key={o}>{o}</code>)}</li>
              </ul>
            )}
            <p>
              Flagsmith says:{" "}
              <strong className={status?.flags[flag] ? "on" : "off"}>
                {status?.flags[flag] === undefined || status?.flags[flag] === null ? "…" : status.flags[flag] ? "ON" : "OFF"}
              </strong>
              {!running && status?.flags[flag] !== undefined && (
                <button className="ghost" onClick={() => api.toggle(flag, !status?.flags[flag])}>toggle</button>
              )}
            </p>
            <StarBorder as="button" className="cta" onClick={start} disabled={running || !flag} color="#22c55e" duration={4}>
              {running ? "Drill running…" : "Run emergency drill"}
            </StarBorder>
            {err && <p className="error">{err}</p>}
            {status?.error && <p className="error">{status.error}</p>}
          </SpotlightCard>

          <SpotlightCard className="panel" spotlightColor="rgba(56,189,248,0.2)">
            <h3>Services (live)</h3>
            {services.map((s) => {
              const st = status?.services[s];
              const fv = st?.flags?.[flag];
              return (
                <div key={s} className="svc-live">
                  <div className="svc-top">
                    <strong>{s}</strong>
                    <span className={`dot ${st?.reachable ? "up" : "down"}`} />
                  </div>
                  <div className="muted small">
                    believes <code>{flag}</code> = <strong className={fv?.enabled ? "on" : "off"}>{fv ? (fv.enabled ? "ON" : "OFF") : "?"}</strong>
                    {fv?.source && <> via <code>{fv.source}</code></>}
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
          </SpotlightCard>
        </section>

        {live && !view && (
          <section>
            <div className="run-head">
              <h2>
                Drill {live.id} ·{" "}
                {live.status === "running"
                  ? <DecryptedText text="RUNNING" speed={60} maxIterations={14} animateOn="view" />
                  : <span className={`verdict verdict-${live.status}`}>{live.status === "pass" ? "PROVEN" : live.status.toUpperCase()}</span>}
              </h2>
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

        {view && (
          <section>
            <div className="run-head">
              <h2>Report {view.id} · <span className={`verdict verdict-${view.status}`}>{view.status === "pass" ? "PROVEN" : view.status.toUpperCase()}</span></h2>
              <div>
                <a className="ghost" href={`/api/runs/${view.id}/report.html`} target="_blank" rel="noreferrer">HTML report ↗</a>
                <button className="ghost" onClick={() => setSelected(null)}>close</button>
              </div>
            </div>
            {view.scenarios.map((sc) => (
              <ScenarioCard key={sc.name} title={sc.title} description={sc.description} fault={sc.fault}
                result={sc} samples={sc.samples ?? []} services={view.services} budgetMs={view.policy.max_propagation_ms} />
            ))}
          </section>
        )}

        <section>
          <h3>History</h3>
          <table className="history">
            <thead><tr><th>Run</th><th>Flag</th><th>Verdict</th><th>Scenarios</th><th /></tr></thead>
            <tbody>
              {(runs ?? []).map((r) => (
                <tr key={r.id}>
                  <td><code>{r.id}</code></td>
                  <td>{r.flag}</td>
                  <td><span className={`badge badge-${r.status}`}>{r.status}</span></td>
                  <td>{r.scenarios.map((s) => <span key={s.name} className={`pip pip-${s.status}`} title={`${s.name}: ${s.status}`} />)}</td>
                  <td><button className="ghost" onClick={() => api.run(r.id).then(setSelected)}>open</button></td>
                </tr>
              ))}
              {runs && runs.length === 0 && <tr><td colSpan={5} className="muted">No drills yet.</td></tr>}
            </tbody>
          </table>
        </section>
        <footer className="muted small">Jetvo · built on open-source Flagsmith · UI components from React Bits</footer>
      </main>
    </>
  );
}

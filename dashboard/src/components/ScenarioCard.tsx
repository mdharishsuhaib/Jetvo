import type { ScenarioResult, Sample } from "../api";
import SpotlightCard from "./reactbits/SpotlightCard/SpotlightCard";
import CountUp from "./reactbits/CountUp/CountUp";
import Timeline from "./Timeline";

const SPOT = { pass: "rgba(61,220,151,0.18)", fail: "rgba(255,90,54,0.22)", unknown: "rgba(245,184,61,0.18)", error: "rgba(245,184,61,0.18)", running: "rgba(232,236,233,0.12)" };

export default function ScenarioCard({
  title, description, phase, fault, result, samples, services, budgetMs,
}: {
  title: string; description: string; phase?: string; fault?: string;
  result: ScenarioResult | null; samples: Sample[]; services: string[]; budgetMs: number;
}) {
  const status = result?.status ?? (phase ? "running" : "pending");
  return (
    <SpotlightCard className="scenario" spotlightColor={SPOT[status as keyof typeof SPOT] ?? "rgba(255,255,255,0.1)"}>
      <div className="scenario-head">
        <div>
          <h3>{title}</h3>
          <p className="muted">{description}</p>
        </div>
        <span className={`badge badge-${status}`}>{status === "running" ? phase : status}</span>
      </div>
      {(fault ?? result?.fault) && <p className="fault">fault · <code>{fault ?? result?.fault}</code></p>}
      {result?.error && <p className="error">{result.error}</p>}
      {samples.length > 0 && <Timeline samples={samples} services={services} budgetMs={budgetMs} />}
      {result && Object.keys(result.services).length > 0 && (
        <div className="svc-grid">
          {Object.entries(result.services).map(([name, r]) => (
            <div key={name} className={`svc svc-${r.verdict}`}>
              <div className="svc-top">
                <strong>{name}</strong>
                <span className={`badge badge-${r.verdict}`}>{r.verdict}</span>
              </div>
              <div className="metrics">
                <div>
                  <span className="metric">{r.propagation_ms === null ? "never" : <><CountUp to={r.propagation_ms} duration={0.8} trigger="load" /> ms</>}</span>
                  <span className="muted">flag seen OFF</span>
                </div>
                <div>
                  <span className="metric"><CountUp to={r.leaked_executions} duration={0.8} trigger="load" /></span>
                  <span className="muted">runs past budget</span>
                </div>
                <div>
                  <span className="metric">{r.blocked_after_budget ?? "-"}</span>
                  <span className="muted">real requests blocked</span>
                </div>
                <div>
                  <span className="metric metric-text">{r.sources_seen.join(", ") || "-"}</span>
                  <span className="muted">flag source</span>
                </div>
              </div>
              <p>{r.finding}</p>
              {r.recommendation && <p className="fix">fix → {r.recommendation}</p>}
            </div>
          ))}
        </div>
      )}
    </SpotlightCard>
  );
}

import type { ScenarioResult, Sample } from "../api";
import BorderGlow from "./reactbits/BorderGlow/BorderGlow";
import Counter from "./reactbits/Counter/Counter";
import Timeline from "./Timeline";

// Jetvo palette only: green = proven, red = failed, amber = unknown, white = running.
const GLOW: Record<string, { hsl: string; colors: string[] }> = {
  pass: { hsl: "154 70 55", colors: ["#3ddc97", "#1f8f5f", "#e8ece9"] },
  fail: { hsl: "12 100 61", colors: ["#ff5a36", "#a8321c", "#e8ece9"] },
  unknown: { hsl: "40 90 60", colors: ["#f5b83d", "#a87a1f", "#e8ece9"] },
  error: { hsl: "40 90 60", colors: ["#f5b83d", "#a87a1f", "#e8ece9"] },
  running: { hsl: "150 8 90", colors: ["#e8ece9", "#3ddc97", "#6e7873"] },
  pending: { hsl: "150 8 60", colors: ["#6e7873", "#2a302d", "#e8ece9"] },
};

/** React Bits Counter: an odometer whose digits roll to the measured value. */
const Num = ({ v }: { v: number }) => <Counter value={v} duration={0.8} fontSize="inherit" fontWeight="inherit" textColor="inherit" tabular />;

export default function ScenarioCard({
  title, description, phase, fault, result, samples, services, budgetMs,
}: {
  title: string; description: string; phase?: string; fault?: string;
  result: ScenarioResult | null; samples: Sample[]; services: string[]; budgetMs: number;
}) {
  const status = result?.status ?? (phase ? "running" : "pending");
  const g = GLOW[status] ?? GLOW.pending;
  return (
    <BorderGlow className="scenario" glowColor={g.hsl} colors={g.colors} backgroundColor="#111412" borderRadius={14}
      glowRadius={34} glowIntensity={status === "running" ? 1.2 : 0.9} animated={status === "running"} fillOpacity={0.25}>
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
                  <span className="metric">{r.propagation_ms === null ? "never" : <><Num v={r.propagation_ms} /> ms</>}</span>
                  <span className="muted">flag seen OFF</span>
                </div>
                <div>
                  <span className="metric"><Num v={r.leaked_executions} /></span>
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
    </BorderGlow>
  );
}

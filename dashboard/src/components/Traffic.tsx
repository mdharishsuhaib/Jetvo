import type { Receipt } from "../api";
import { fmtAge } from "./ui";

export interface TrafficPoint { t: number; executed: number | null; blocked: number | null; reporting: number; silent: number }

/** Real traffic telemetry: counters the guards report about real requests. Jetvo generates none, and a dry-run probe is never counted. */
export default function Traffic({ flag, receipt, series }: { flag: string; receipt: Receipt | null; series: TrafficPoint[] }) {
  const pts = series.slice(-90);
  const max = Math.max(1, ...pts.map((p) => (p.executed ?? 0) + (p.blocked ?? 0)));
  const W = 720, H = 120, bw = W / 90;
  const tot = receipt?.traffic;
  return (
    <div className="apps">
      <section className="block-sec">
        <div className="sec-head">
          <div>
            <div className="eyebrow">Real traffic telemetry · {flag}</div>
            <h2 className="h-xl">Are real requests being executed or blocked?</h2>
          </div>
          <p className="muted small">Source: cumulative <code>executed</code> / <code>blocked</code> counters that each guard reports about requests it really
            handled. Missing telemetry is shown as missing, never as zero. Business payloads never leave your application.</p>
        </div>

        <div className="kpis">
          <div className="panel kpi"><span className="eyebrow">executed · all time</span><strong>{tot ? tot.executed_total : "—"}</strong><span className="muted small">sum over reporting guards</span></div>
          <div className="panel kpi"><span className="eyebrow">blocked · all time</span><strong>{tot ? tot.blocked_total : "—"}</strong><span className="muted small">turned away by the guard</span></div>
          <div className="panel kpi"><span className="eyebrow">guards reporting</span><strong className={tot && tot.guards_silent ? "s-UNKNOWN" : ""}>{tot ? `${tot.guards_reporting} / ${tot.guards_reporting + tot.guards_silent}` : "—"}</strong><span className="muted small">{tot?.guards_silent ? `${tot.guards_silent} without telemetry` : "all report counters"}</span></div>
          <div className="panel kpi"><span className="eyebrow">as of receipt</span><strong className="mono small">{receipt ? receipt.id.slice(4) : "—"}</strong><span className="muted small">{receipt ? new Date(receipt.created_at).toLocaleString() : "no receipt yet"}</span></div>
        </div>

        <div className="panel">
          <div className="eyebrow">Per watch check, since this page was opened ({pts.length} checks)</div>
          {pts.length === 0 ? <p className="muted small">Waiting for the next watch check…</p> : (
            <svg viewBox={`0 0 ${W} ${H + 18}`} className="traffic-chart" role="img" aria-label="Executed and blocked requests per watch check">
              {pts.map((p, i) => {
                const ex = p.executed ?? 0, bl = p.blocked ?? 0;
                const hx = (ex / max) * H, hb = (bl / max) * H;
                return (
                  <g key={p.t} transform={`translate(${i * bw},0)`}>
                    {p.executed == null ? <rect x={1} y={H - 4} width={bw - 2} height={4} className="bar-none"><title>{new Date(p.t).toLocaleTimeString()}: no counters (baseline or no telemetry)</title></rect> : <>
                      <rect x={1} y={H - hx - hb} width={bw - 2} height={hx} className="bar-ex"><title>{new Date(p.t).toLocaleTimeString()}: {ex} executed</title></rect>
                      <rect x={1} y={H - hb} width={bw - 2} height={hb} className="bar-bl"><title>{new Date(p.t).toLocaleTimeString()}: {bl} blocked</title></rect>
                    </>}
                  </g>
                );
              })}
              <line x1={0} x2={W} y1={H} y2={H} className="axis" />
              <text x={0} y={H + 14} className="axis-t">{pts[0] && new Date(pts[0].t).toLocaleTimeString()}</text>
              <text x={W} y={H + 14} textAnchor="end" className="axis-t">{pts.length ? new Date(pts[pts.length - 1].t).toLocaleTimeString() : ""}</text>
            </svg>
          )}
          <div className="legend small"><span><i className="sw sw-ex" /> executed</span><span><i className="sw sw-bl" /> blocked</span><span><i className="sw sw-none" /> no counters</span></div>
        </div>
      </section>

      <section className="block-sec">
        <h3>Per guard (latest receipt)</h3>
        <table className="history">
          <thead><tr><th>Service</th><th>Instance</th><th>Guard</th><th>Executed</th><th>Blocked</th><th>Since previous check</th><th>Counting since</th></tr></thead>
          <tbody>
            {(receipt?.guards ?? []).map((g) => {
              const t = g.traffic;
              return (
                <tr key={`${g.instance_id}-${g.guard}`}>
                  <td>{g.service}</td><td className="mono small">{g.instance_id ?? "—"}</td><td><code>{g.guard}</code></td>
                  {t?.reported ? <>
                    <td className="mono">{t.executed_total}</td><td className="mono">{t.blocked_total}</td>
                    <td className="mono small">{t.executed_delta == null ? <span className="muted">baseline</span> : `+${t.executed_delta} / +${t.blocked_delta} in ${fmtAge(t.window_ms ?? null)}`}</td>
                    <td className="small muted">{t.counting_since ? new Date(t.counting_since).toLocaleString() : "—"}</td>
                  </> : <td colSpan={4} className="muted small">{g.registered ? "this guard reports no counters: missing telemetry, not zero traffic" : "not registered"}</td>}
                </tr>
              );
            })}
            {!receipt && <tr><td colSpan={7} className="muted">No receipt for this flag yet.</td></tr>}
          </tbody>
        </table>
        <p className="muted small">{tot?.note}</p>
      </section>
    </div>
  );
}

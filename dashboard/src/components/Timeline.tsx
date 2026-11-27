import type { Sample } from "../api";

const COLORS = ["#a78bfa", "#38bdf8", "#f472b6", "#facc15"];

/** Protected-operation executions per sample, per service, relative to the kill (t = 0). */
export default function Timeline({ samples, services, budgetMs }: { samples: Sample[]; services: string[]; budgetMs: number }) {
  const W = 760, H = 180, P = 28;
  const tMax = Math.max(budgetMs + 2000, ...samples.map((s) => s.t), 1);
  const vMax = Math.max(4, ...samples.flatMap((s) => services.map((n) => s.services[n]?.protected ?? 0)));
  const x = (t: number) => P + (t / tMax) * (W - 2 * P);
  const y = (v: number) => H - P - (v / vMax) * (H - 2 * P);

  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="timeline" role="img" aria-label="Protected operations after kill">
      <rect x={x(budgetMs)} y={P / 2} width={W - P - x(budgetMs)} height={H - 1.5 * P} fill="rgba(239,68,68,0.08)" />
      <line x1={x(0)} x2={x(0)} y1={P / 2} y2={H - P} stroke="#ef4444" strokeWidth={2} />
      <text x={x(0) + 4} y={P / 2 + 10} fill="#ef4444" fontSize={11}>KILL</text>
      <line x1={x(budgetMs)} x2={x(budgetMs)} y1={P / 2} y2={H - P} stroke="#f59e0b" strokeDasharray="4 4" />
      <text x={x(budgetMs) + 4} y={P / 2 + 10} fill="#f59e0b" fontSize={11}>budget {budgetMs} ms</text>
      <line x1={P} x2={W - P} y1={H - P} y2={H - P} stroke="#3f3f46" />
      <text x={P} y={H - 8} fill="#71717a" fontSize={10}>0 s</text>
      <text x={W - P - 30} y={H - 8} fill="#71717a" fontSize={10}>{(tMax / 1000).toFixed(1)} s</text>
      {services.map((svc, i) => {
        const pts = samples.filter((s) => s.services[svc]?.reachable).map((s) => `${x(s.t)},${y(s.services[svc]?.protected ?? 0)}`);
        return (
          <g key={svc}>
            <polyline points={pts.join(" ")} fill="none" stroke={COLORS[i % COLORS.length]} strokeWidth={2.2} strokeLinejoin="round" />
            <circle cx={W - P - 120} cy={P / 2 + 22 + i * 16} r={4} fill={COLORS[i % COLORS.length]} />
            <text x={W - P - 110} y={P / 2 + 26 + i * 16} fill="#d4d4d8" fontSize={11}>{svc}</text>
          </g>
        );
      })}
    </svg>
  );
}

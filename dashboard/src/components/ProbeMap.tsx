import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { GuardRow, Instance, Receipt, VStatus } from "../api";
import { Glyph, fmtAge } from "./ui";
import MagicRings from "./reactbits/MagicRings/MagicRings";

type Row = Pick<GuardRow, "service" | "guard" | "instance_id"> & Partial<Omit<GuardRow, "status">> & { status: VStatus | "PENDING" };

interface Props {
  receipt: Receipt | null;
  registry: Instance[] | null;
  flag: string;
  requestedOn: boolean | null | undefined;
  probing: boolean;
  busy: string;
  onResync: (instanceId: string) => void;
}

const ROW_H = 150;
const GAP = 14;

// Protection (is it blocked?) and proof (did it get the OFF?) are different answers.
const PROT: Record<string, string> = {
  "proven-off": "Protected · proven: received the OFF",
  "blocked-unproven": "Protected by fail-closed · not proven it received the OFF",
  "still-runs": "Not protected · the operation would still run",
  "no-answer": "No answer · protection unknown",
};

/** Signature view: Jetvo on the left, every registered guard on the right, probes travelling the wires. */
export default function ProbeMap({ receipt, registry, flag, requestedOn, probing, busy, onResync }: Props) {
  const wiresRef = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(400);

  useLayoutEffect(() => {
    const el = wiresRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setW(Math.max(80, Math.round(e.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const rows: Row[] = receipt
    ? receipt.guards
    : (registry ?? []).flatMap((i) => i.guards.filter((g) => g.flag === flag).map((g) => ({
        service: i.service, guard: g.name, instance_id: i.instance_id, status: "PENDING" as const,
      })));

  const n = Math.max(rows.length, 1);
  const H = n * ROW_H + (n - 1) * GAP;
  const cy = (i: number) => i * (ROW_H + GAP) + ROW_H / 2;
  const out = (i: number) => `M 0 ${H / 2} C ${w * 0.55} ${H / 2}, ${w * 0.45} ${cy(i)}, ${w} ${cy(i)}`;
  const back = (i: number) => `M ${w} ${cy(i)} C ${w * 0.45} ${cy(i)}, ${w * 0.55} ${H / 2}, 0 ${H / 2}`;
  // Instance ids change on restart; fall back to the live instance of the same service.
  const inst = (id: string | null, service: string) =>
    registry?.find((r) => r.instance_id === id) ?? registry?.find((r) => r.service === service);

  // Replay the travelling probes whenever a new sweep lands.
  const [replay, setReplay] = useState(receipt?.id ?? "");
  useEffect(() => { if (receipt?.id) setReplay(receipt.id); }, [receipt?.id]);

  return (
    <div className="map" style={{ ["--map-h" as string]: `${H}px` }}>
      <div className="map-src">
        <div className="eyebrow">Control plane</div>
        <div className="src-flag mono">{flag}</div>
        <div className="src-state">
          <span className="muted">Flagsmith requests</span>
          <strong className={requestedOn ? "t-failed" : requestedOn === false ? "t-verified" : "muted"}>
            {requestedOn === true ? "ON" : requestedOn === false ? "OFF" : "…"}
          </strong>
        </div>
        <div className="src-emitter">
          {/* React Bits MagicRings (WebGL2): probe waves pulsing out of the control plane. No fake data: it only
              reflects whether Jetvo is really probing right now (fast, bright) or idling between watch ticks. */}
          <div className={`emitter-scope ${probing ? "is-live" : ""}`} aria-hidden>
            <MagicRings
              color={requestedOn === false ? "#3ddc97" : requestedOn ? "#ff5a36" : "#f5b83d"}
              colorTwo={requestedOn === false ? "#1f8f5f" : requestedOn ? "#a8321c" : "#a87a1f"}
              ringCount={probing ? 7 : 5}
              motion="pulse"
              speed={probing ? 1.8 : 0.45}
              lineThickness={probing ? 2.6 : 2}
              glow={probing ? 1.6 : 1.1}
              baseRadius={0.3}
              radiusStep={0.13}
              expansion={0.14}
              tilt={58}
              dispersion={0.15}
              opacity={1}
              followMouse={false}
              clickBurst={false}
              theme="dark"
              maxDevicePixelRatio={1.5}
            />
          </div>
          <span className="small muted">{probing ? "Probing every guard now" : "Jetvo probe emitter"}</span>
        </div>
      </div>

      <div className="map-wires" ref={wiresRef} aria-hidden>
        <svg width={w} height={H} viewBox={`0 0 ${w} ${H}`}>
          {rows.map((r, i) => (
            <path key={`${r.instance_id}-${r.guard}`} d={out(i)} className={`wire wire--${r.status}`} />
          ))}
        </svg>
        {rows.map((r, i) => (
          <div key={`${replay}-${i}`} className="packets" style={{ ["--i" as string]: i }}>
            <span className={`pk pk-out ${r.status === "UNKNOWN" ? "pk-lost" : ""}`} style={{ offsetPath: `path("${out(i)}")` }} />
            {r.status !== "UNKNOWN" && r.status !== "PENDING" && (
              <span className={`pk pk-back pk--${r.status}`} style={{ offsetPath: `path("${back(i)}")` }} />
            )}
          </div>
        ))}
        {probing && rows.map((r, i) => (
          <span key={`loop-${i}`} className="pk pk-loop" style={{ offsetPath: `path("${out(i)}")`, ["--i" as string]: i }} />
        ))}
      </div>

      <ul className="map-guards">
        {rows.length === 0 && <li className="guard guard--empty">No guard has registered for <code>{flag}</code>. Nothing can be verified.</li>}
        {rows.map((r, i) => {
          const live = inst(r.instance_id, r.service);
          return (
            <li key={`${replay}-${r.instance_id}-${r.guard}`} className={`guard guard--${r.status}`} style={{ ["--i" as string]: i }}>
              <div className="guard-top">
                <div>
                  <div className="guard-svc">{r.service}</div>
                  <code className="guard-name">{r.guard}</code>
                </div>
                <div className={`guard-status s-${r.status}`}>
                  <Glyph status={r.status} />
                  <span>{r.status === "PENDING" ? "NOT PROBED" : r.status}</span>
                </div>
              </div>
              <div className="guard-facts mono">
                <span>{r.decision ? (r.decision === "deny" ? "denied" : "allowed") : r.status === "PENDING" ? "awaiting sweep" : "no answer"}</span>
                <span>flag {r.observed_flag === true ? "ON" : r.observed_flag === false ? "OFF" : "?"}</span>
                <span>data {fmtAge(r.config_age_ms ?? null)}</span>
                <span>{live ? `beat ${fmtAge(live.heartbeat_age_ms)}` : "not registered"}</span>
              </div>
              {r.status !== "PENDING" && r.traffic && (
                <div className="guard-traffic mono" title="Real requests counted by the guard itself. Probes are never counted.">
                  {r.traffic.reported
                    ? <>real traffic · {r.traffic.executed_total} ran · {r.traffic.blocked_total} blocked
                        {r.traffic.executed_delta != null && <span className="muted"> (+{r.traffic.executed_delta}/+{r.traffic.blocked_delta} since last check)</span>}</>
                    : <span className="s-UNKNOWN">no traffic telemetry from this guard</span>}
                </div>
              )}
              {r.protection && r.status !== "PENDING" && (
                <div className={`guard-prot prot--${r.protection}`}>
                  {PROT[r.protection]}
                </div>
              )}
              {live && r.status !== "VERIFIED" && r.status !== "PENDING" && requestedOn === false && (
                <button className="btn btn--quiet guard-fix" disabled={!!busy} onClick={() => onResync(live.instance_id)}>
                  {busy === `resync-${live.instance_id}` ? "Resyncing…" : "Resync and re-probe"}
                </button>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

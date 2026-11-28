import type { VStatus } from "../api";
import StatusMark, { type StatusMarkStatus } from "./reactbits/StatusMark/StatusMark";
import RBHoldButton from "./reactbits/HoldButton/HoldButton";

export const fmtAge = (ms: number | null | undefined) =>
  ms == null ? "—" : ms < 1000 ? `${Math.round(ms)} ms` : ms < 60000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms / 60000)} min`;

export const onOff = (v: boolean | null | undefined) => (v === true ? "ON" : v === false ? "OFF" : "—");

// Signal colours (StatusMark takes literal colours, not CSS variables, for its SVG strokes).
const C = { verified: "#3ddc97", failed: "#ff5a36", unknown: "#f5b83d", idle: "#6e7873", probe: "#e8ece9" };

/**
 * Status is never colour alone. React Bits StatusMark gives each state its own shape:
 * VERIFIED = drawn check, FAILED = drawn cross, UNKNOWN = dashed (broken) ring,
 * probing = a spinning arc while a real probe is in flight.
 */
export function Glyph({ status, size = 16, probing = false }: { status: VStatus | "PENDING"; size?: number; probing?: boolean }) {
  const s: StatusMarkStatus = probing ? "running"
    : status === "VERIFIED" ? "done" : status === "FAILED" ? "failed" : "pending";
  const ring = probing ? C.probe : status === "UNKNOWN" ? C.unknown : C.idle;
  return (
    <span className="glyph" aria-hidden>
      <StatusMark status={s} size={size} strokeWidth={2} dashes={status === "UNKNOWN" ? 6 : 10}
        color={ring} doneColor={C.verified} errorColor={C.failed} fillOpacity={0.12} strike={false} />
    </span>
  );
}

/** Press and hold to confirm a destructive action (React Bits HoldButton: pointer, Space and Enter). */
export function HoldButton({ label, doneLabel, ms = 1200, disabled, onConfirm }: {
  label: string; doneLabel: string; ms?: number; disabled?: boolean; onConfirm: () => void;
}) {
  return (
    <RBHoldButton
      className="hold"
      size="lg"
      radius={4}
      holdTime={ms}
      releaseTime={220}
      backgroundColor="#181c1a"
      fillColor={C.failed}
      textColor="#e8ece9"
      fillTextColor="#0a0c0b"
      wave
      waveAmplitude={4}
      glow={false}
      resetAfter={1600}
      disabled={disabled}
      doneLabel={doneLabel}
      onHold={onConfirm}
    >
      {label}
    </RBHoldButton>
  );
}

import { useEffect, useState } from "react";
import QRCode from "qrcode";
import { api, can, type FlagsmithProbe, type Member, type Invite, type Role, type WorkspaceInfo } from "../api";

const when = (t: number | null | undefined) => (t ? new Date(t).toLocaleString() : "—");

function FlagsmithConnect({ ws, onChanged }: { ws: WorkspaceInfo; onChanged: () => void }) {
  const fs = ws.flagsmith;
  const [url, setUrl] = useState(fs?.url ?? "");
  const [token, setToken] = useState("");
  const [type, setType] = useState(fs?.token_type ?? "token");
  const [probe, setProbe] = useState<FlagsmithProbe | null>(null);
  const [project, setProject] = useState<number | "">(fs?.project ?? "");
  const [env, setEnv] = useState(fs?.environment_key ?? "");
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const stored = !!fs?.token;

  async function test(p?: number) {
    setBusy("test"); setErr("");
    try { setProbe(await api.testFlagsmith({ url, token: token || undefined, token_type: type, project: p })); }
    catch (e) { setErr(String(e).replace(/^Error: /, "")); setProbe(null); } finally { setBusy(""); }
  }
  async function connect() {
    setBusy("save"); setErr("");
    try { await api.connectFlagsmith({ url, token: token || undefined, token_type: type, project: Number(project), environment_key: env }); setToken(""); onChanged(); }
    catch (e) { setErr(String(e).replace(/^Error: /, "")); } finally { setBusy(""); }
  }

  return (
    <div className="panel form-grid">
      <label className="field"><span className="eyebrow">Flagsmith URL</span>
        <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://flagsmith.company.com or https://api.flagsmith.com" /></label>
      <label className="field"><span className="eyebrow">Admin API token {stored && <span className="muted">· stored: {fs?.token}</span>}</span>
        <input type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" placeholder={stored ? "leave empty to keep the stored token" : "Account settings → API keys"} /></label>
      <label className="field"><span className="eyebrow">Token type</span>
        <select value={type} onChange={(e) => setType(e.target.value)}><option value="token">user API token (Token …)</option><option value="api-key">organisation API key (Api-Key …)</option></select></label>
      <div className="form-actions"><button className="btn btn--quiet" disabled={!url || (!token && !stored) || !!busy} onClick={() => test()}>{busy === "test" ? "Testing…" : "Test connection"}</button></div>
      {probe && <>
        <p className="small s-VERIFIED">Reached Flagsmith in {probe.latency_ms} ms · {probe.projects.length} project(s) visible.</p>
        <label className="field"><span className="eyebrow">Project</span>
          <select value={project} onChange={(e) => { const p = Number(e.target.value); setProject(p); setEnv(""); test(p); }}>
            <option value="">choose…</option>{probe.projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
        {probe.environments && <label className="field"><span className="eyebrow">Environment</span>
          <select value={env} onChange={(e) => setEnv(e.target.value)}><option value="">choose…</option>
            {probe.environments.map((e) => <option key={e.api_key} value={e.api_key}>{e.name}</option>)}</select></label>}
        {probe.features && <p className="muted small">{probe.features.length} feature(s) in this project: {probe.features.slice(0, 12).map((f) => f.name).join(", ")}{probe.features.length > 12 ? "…" : ""}</p>}
        <div className="form-actions"><button className="btn btn--primary" disabled={!project || !env || !!busy} onClick={connect}>{busy === "save" ? "Connecting…" : "Connect this environment"}</button></div>
      </>}
      {fs?.connected_at && <p className="muted small">Connected to {fs.project_name} · {fs.environment_name} by {fs.connected_by} on {when(fs.connected_at)}.</p>}
      {err && <p className="error" role="alert">{err}</p>}
      <p className="muted small">The token is encrypted at rest (JETVO_SECRET_KEY) and used only by the server. It is never returned to a browser; only its last four characters are shown.</p>
    </div>
  );
}

function Members({ role, me }: { role: Role; me: string }) {
  const [data, setData] = useState<{ members: Member[]; invites: Invite[] } | null>(null);
  const [email, setEmail] = useState("");
  const [r, setR] = useState<Role>("viewer");
  const [link, setLink] = useState<{ link: string; emailed: boolean | null } | null>(null);
  const [err, setErr] = useState("");
  const load = () => api.members().then(setData).catch((e) => setErr(String(e)));
  useEffect(() => { load(); }, []);
  const admin = can(role, "admin");
  const act = (fn: () => Promise<unknown>) => fn().then(load).catch((e) => setErr(String(e).replace(/^Error: /, "")));
  return (
    <>
      <table className="history">
        <thead><tr><th>Member</th><th>Role</th><th>Since</th><th /></tr></thead>
        <tbody>
          {(data?.members ?? []).map((m) => (
            <tr key={m.id}>
              <td>{m.name} <span className="muted small">{m.email}</span></td>
              <td>{admin && m.email !== me ? (
                <select value={m.role} onChange={(e) => act(() => api.setRole(m.id, e.target.value as Role))}>
                  {(["viewer", "operator", "admin", "owner"] as Role[]).map((x) => <option key={x}>{x}</option>)}</select>) : <span className="mono small">{m.role}</span>}</td>
              <td className="small muted">{when(m.created_at)}</td>
              <td>{admin && m.email !== me && <button className="btn btn--quiet" onClick={() => { if (confirm(`Remove ${m.email} from this workspace?`)) act(() => api.removeMember(m.id)); }}>Remove</button>}</td>
            </tr>
          ))}
          {(data?.invites ?? []).map((i) => (
            <tr key={i.email + i.created_at}><td className="muted">{i.email} <span className="small">(invited by {i.created_by})</span></td><td className="mono small">{i.role}</td>
              <td className="small muted">expires {when(i.expires_at)}</td><td /></tr>
          ))}
          {data && data.members.length === 0 && <tr><td colSpan={4} className="muted">Only the Jetvo administrator has access to this workspace.</td></tr>}
        </tbody>
      </table>
      {admin && <form className="row-form" onSubmit={(e) => { e.preventDefault(); api.invite(email.trim(), r).then((x) => { setLink(x); setEmail(""); load(); }).catch((x) => setErr(String(x))); }}>
        <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="colleague@company.com" required aria-label="Invite email" />
        <select value={r} onChange={(e) => setR(e.target.value as Role)} aria-label="Role">{(["viewer", "operator", "admin", ...(role === "owner" ? ["owner"] : [])] as Role[]).map((x) => <option key={x}>{x}</option>)}</select>
        <button className="btn btn--quiet" disabled={!email.trim()}>Invite</button>
      </form>}
      {link && <div className="secret" role="status"><span className="eyebrow">invite link · single use · 7 days {link.emailed ? "· also emailed" : ""}</span><code className="mono">{link.link}</code>
        <button className="btn btn--quiet" onClick={() => navigator.clipboard?.writeText(link.link)}>Copy</button></div>}
      <p className="muted small">viewer reads · operator also runs sweeps, kill-and-verify, flag toggles, resync · admin also manages credentials, flags, channels, members, Flagsmith · owner also deletes the workspace.</p>
      {err && <p className="error">{err}</p>}
    </>
  );
}

function QR({ text }: { text: string }) {
  // Rendered locally (no third-party QR service ever sees the secret). White quiet zone so phone cameras read it.
  const [src, setSrc] = useState("");
  useEffect(() => {
    let live = true;
    QRCode.toDataURL(text, { errorCorrectionLevel: "M", margin: 4, width: 232, color: { dark: "#000000", light: "#ffffff" } })
      .then((u) => { if (live) setSrc(u); }).catch(() => setSrc(""));
    return () => { live = false; };
  }, [text]);
  return src ? <img src={src} width={232} height={232} alt="Two-factor setup QR code" style={{ borderRadius: 6 }} /> : null;
}

function TwoFactor() {
  const [on, setOn] = useState<boolean | null>(null);
  const [setup, setSetup] = useState<{ secret: string; otpauth_uri: string } | null>(null);
  const [code, setCode] = useState("");
  const [pw, setPw] = useState("");
  const [msg, setMsg] = useState("");
  const load = () => api.me().then((m) => setOn(!!m.two_factor)).catch(() => setOn(null));
  useEffect(() => { load(); }, []);
  const fail = (e: unknown) => setMsg(String(e).replace(/^Error: \d+ /, ""));
  if (on === null) return <p className="muted small">Two-factor sign-in is for user accounts (not the automation token).</p>;
  return (
    <div className="panel form-grid">
      <p className="small">{on ? <span className="s-VERIFIED">On.</span> : <span className="s-UNKNOWN">Off.</span>} With two-factor on, signing in needs your password and a 6-digit code from an authenticator app (1Password, Google Authenticator, Authy, Bitwarden…).</p>
      {!on && !setup && <div className="form-actions"><button className="btn btn--quiet" onClick={() => api.otpSetup().then(setSetup).catch(fail)}>Set up two-factor</button></div>}
      {!on && setup && <>
        <p className="small">Scan this with your authenticator app (or choose <em>enter a setup key</em> and type the key below). Don't screenshot or share it.</p>
        <QR text={setup.otpauth_uri} />
        <label className="field"><span className="eyebrow">Setup key</span><input readOnly value={setup.secret.replace(/(.{4})/g, "$1 ").trim()} className="mono" onFocus={(e) => e.target.select()} /></label>
        <label className="field"><span className="eyebrow">Code shown by the app</span>
          <input value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))} inputMode="numeric" autoComplete="one-time-code" /></label>
        <div className="form-actions"><button className="btn btn--primary" disabled={code.length !== 6}
          onClick={() => api.otpEnable(code).then(() => { setSetup(null); setCode(""); setMsg("Two-factor is on. You'll need a code at your next sign-in."); load(); }).catch(fail)}>Turn on</button></div>
      </>}
      {on && <>
        <label className="field"><span className="eyebrow">Password</span><input type="password" value={pw} onChange={(e) => setPw(e.target.value)} autoComplete="current-password" /></label>
        <label className="field"><span className="eyebrow">Current code</span>
          <input value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))} inputMode="numeric" autoComplete="one-time-code" /></label>
        <div className="form-actions"><button className="btn btn--quiet" disabled={!pw || code.length !== 6}
          onClick={() => api.otpDisable(code, pw).then(() => { setPw(""); setCode(""); setMsg("Two-factor is off."); load(); }).catch(fail)}>Turn off two-factor</button></div>
      </>}
      {msg && <p className="small muted" role="status">{msg}</p>}
      <p className="muted small">The secret is stored encrypted (JETVO_SECRET_KEY). Each code works once. There are no recovery codes: if you lose the authenticator, the server operator runs <code>jetvo reset-2fa &lt;user&gt;</code> on the server itself.</p>
    </div>
  );
}

export default function Settings({ ws, me, onChanged, onDeleted }: { ws: WorkspaceInfo | null; me: string; onChanged: () => void; onDeleted: () => void }) {
  const [name, setName] = useState("");
  const [every, setEvery] = useState("");
  const [proof, setProof] = useState("");
  const [cool, setCool] = useState("");
  const [msg, setMsg] = useState("");
  useEffect(() => {
    if (!ws) return;
    setName(ws.name); setEvery(String(ws.watch.every_ms / 1000)); setProof(String(ws.watch.proof_every_ms / 60000)); setCool(String((ws.cooldown_ms ?? 0) / 60000));
  }, [ws?.id, ws?.name, ws?.watch.every_ms, ws?.watch.proof_every_ms, ws?.cooldown_ms]);
  if (!ws) return <p className="muted">Loading…</p>;
  const admin = can(ws.role, "admin");
  const save = () => api.patchWorkspace({ name, every_ms: Math.round(Number(every) * 1000), proof_every_ms: Math.round(Number(proof) * 60000), cooldown_ms: Math.round(Number(cool) * 60000) })
    .then(() => { setMsg("Saved. The watch restarted with the new cadence."); onChanged(); }).catch((e) => setMsg(String(e)));

  return (
    <div className="apps">
      <section className="block-sec">
        <div className="sec-head">
          <div><div className="eyebrow">Workspace settings · you are {ws.role}</div><h2 className="h-xl">{ws.name}</h2></div>
          <p className="muted small mono">id {ws.id} · created {when(ws.created_at)}</p>
        </div>
        <div className="panel form-grid">
          <label className="field"><span className="eyebrow">Name</span><input value={name} onChange={(e) => setName(e.target.value)} disabled={!admin} /></label>
          <label className="field"><span className="eyebrow">Verify every (seconds)</span><input type="number" min={1} max={3600} value={every} onChange={(e) => setEvery(e.target.value)} disabled={!admin} /></label>
          <label className="field"><span className="eyebrow">Periodic proof while unchanged (minutes)</span><input type="number" min={1} value={proof} onChange={(e) => setProof(e.target.value)} disabled={!admin} /></label>
          <label className="field"><span className="eyebrow">Alert cooldown (minutes)</span><input type="number" min={0} value={cool} onChange={(e) => setCool(e.target.value)} disabled={!admin} /></label>
          {admin && <div className="form-actions"><button className="btn btn--primary" onClick={save}>Save</button></div>}
          {msg && <p className="small muted" role="status">{msg}</p>}
        </div>
      </section>

      <section className="block-sec">
        <div className="sec-head"><h3>Flagsmith connection</h3>
          <p className="muted small">{ws.default ? "The default workspace uses the Flagsmith configured in jetvo.yaml." : "Connect an existing self-hosted (or SaaS) Flagsmith. Nothing is migrated or changed in it."}</p></div>
        {ws.default ? <div className="panel small mono">{ws.flagsmith?.url} · {ws.flagsmith?.source}</div>
          : admin ? <FlagsmithConnect ws={ws} onChanged={onChanged} /> : <div className="panel small">{ws.flagsmith?.url ?? "not connected"}</div>}
      </section>

      <section className="block-sec">
        <h3>Members</h3>
        <Members role={ws.role} me={me} />
      </section>

      <section className="block-sec">
        <h3>Your account · two-factor sign-in</h3>
        <TwoFactor />
      </section>

      {ws.role === "owner" && !ws.default && (
        <section className="block-sec">
          <h3 className="s-FAILED">Delete workspace</h3>
          <p className="muted small">Removes its instances, credentials, receipts, alerts, audit log and members from Jetvo. Your applications and Flagsmith are not touched; their credentials stop working.</p>
          <button className="btn btn--quiet" onClick={() => { if (prompt(`Type the workspace id (${ws.id}) to delete it`) === ws.id) api.deleteWorkspace().then(onDeleted); }}>Delete {ws.name}</button>
        </section>
      )}
    </div>
  );
}

import { useEffect, useState, type FormEvent } from "react";
import { api, setWorkspace } from "../api";

type Mode = "signin" | "signup" | "invite";

/** Sign in, create an account + workspace (when the install allows it), or accept an invite.
 *  The session is an HttpOnly cookie; passwords never touch browser storage. */
export default function Login({ onDone }: { onDone: () => void }) {
  const invite = new URLSearchParams(location.search).get("invite");
  const [mode, setMode] = useState<Mode>(invite ? "invite" : "signin");
  const [user, setUser] = useState("admin");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [wsName, setWsName] = useState("");
  const [signup, setSignup] = useState(false);
  const [inv, setInv] = useState<{ email: string; role: string; workspace: string; existing_account: boolean } | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [otp, setOtp] = useState("");
  const [needOtp, setNeedOtp] = useState(false);

  useEffect(() => { api.options().then((o) => setSignup(o.signup)).catch(() => {}); }, []);
  useEffect(() => { if (invite) api.inviteInfo(invite).then(setInv).catch((e) => setErr(String(e).replace(/^Error: \d+ /, ""))); }, [invite]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setErr(""); setBusy(true);
    try {
      if (mode === "signin") await api.login(user, password, needOtp ? otp : undefined);
      else if (mode === "signup") setWorkspace((await api.signup({ email: user, password, name, workspace: wsName })).workspace);
      else if (invite) { setWorkspace((await api.accept(invite, password, name)).workspace); history.replaceState(null, "", "/"); }
      setPassword(""); setOtp(""); onDone();
    } catch (x) {
      const m = String(x);
      if (mode === "signin" && m.includes("otp_required")) { setNeedOtp(true); setErr(""); }
      else setErr(m.replace(/^Error: \d+ /, ""));
    } finally { setBusy(false); }
  }

  const title = mode === "signin" ? "Sign in to verify kill switches" : mode === "signup" ? "Create your Jetvo workspace" : `Join ${inv?.workspace ?? "a workspace"}`;
  return (
    <main className="login wrap" id="main">
      <form className="login-card panel" onSubmit={submit} aria-labelledby="login-h">
        <div className="brand">
          <img src="/logo-mark.webp" width={30} height={34} alt="" aria-hidden className="mark" />
          <span className="word">Jetvo</span>
        </div>
        <h1 id="login-h" className="h-xl">{title}</h1>
        <p className="muted small">{mode === "invite" && inv ? `You were invited as ${inv.role} (${inv.email}). ${inv.existing_account ? "Enter your existing password." : "Choose a password (10+ characters)."}`
          : mode === "signup" ? "Your workspace is isolated: its applications, receipts, alerts and members are visible only inside it."
          : "Every action you take here (flag changes, drills, credentials) is written to the audit log under your name."}</p>
        {mode !== "invite" && <label className="field"><span className="eyebrow">{mode === "signup" ? "Email" : "Email or user"}</span>
          <input value={user} onChange={(e) => setUser(e.target.value)} autoComplete="username" type={mode === "signup" ? "email" : "text"} required /></label>}
        {mode !== "signin" && !(mode === "invite" && inv?.existing_account) && <label className="field"><span className="eyebrow">Your name</span>
          <input value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" /></label>}
        {mode === "signup" && <label className="field"><span className="eyebrow">Workspace (company or team)</span>
          <input value={wsName} onChange={(e) => setWsName(e.target.value)} required /></label>}
        <label className="field"><span className="eyebrow">Password</span>
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete={mode === "signin" ? "current-password" : "new-password"} minLength={mode === "signin" ? 1 : 10} required autoFocus /></label>
        {needOtp && mode === "signin" && <label className="field"><span className="eyebrow">Two-factor code (from your authenticator app)</span>
          <input value={otp} onChange={(e) => setOtp(e.target.value.replace(/\D/g, "").slice(0, 6))} inputMode="numeric"
            autoComplete="one-time-code" pattern="\d{6}" required autoFocus /></label>}
        <button className="btn btn--primary" disabled={busy || !password || (mode === "invite" && !inv)}>{busy ? "…" : mode === "signin" ? "Sign in" : mode === "signup" ? "Create workspace" : "Accept invite"}</button>
        {err && <p className="error" role="alert">{err}</p>}
        {mode === "signin" && <p className="muted small">The administrator password is <code>JETVO_ADMIN_PASSWORD</code> in this install's <code>.env</code>. Through the public address, two-factor is required.</p>}
        {signup && mode !== "invite" && <button type="button" className="linkish small" onClick={() => { setMode(mode === "signin" ? "signup" : "signin"); setErr(""); if (mode === "signin") setUser(""); }}>
          {mode === "signin" ? "New here? Create a workspace" : "Have an account? Sign in"}</button>}
      </form>
    </main>
  );
}

"""Live: the real administrator signs in THROUGH the public proxy (PROXY v2, exactly as Funnel sends it) and locally.

Run inside the Jetvo container. It reads JETVO_ADMIN_* from the container's own environment and prints no secret:
    docker exec -it jetvo-laptop-jetvo-1 python /app/scripts/e2e_admin_2fa.py          (after a rebuild), or
    Get-Content -Raw scripts\\e2e_admin_2fa.py | docker exec -i jetvo-laptop-jetvo-1 python -        (2FA off only)

With two-factor ON it asks for a fresh 6-digit code from your authenticator (typed by you, never stored or printed).
Use `-it` so the prompt works. Wait for a NEW code each time it asks (each code works once).
"""
import ipaddress, json, os, socket, struct, sys, urllib.error, urllib.request

EDGE = ("10.77.70.10", 7081)            # HAProxy on the edge network
LOCAL = "http://localhost:7070"         # not a trusted proxy: counts as local sign-in
SIG = b"\r\n\r\n\x00\r\nQUIT\n"
VISITOR = "203.0.113.44"                # documentation address standing in for a public visitor


def ppv2(src):
    a = ipaddress.ip_address(src).packed + ipaddress.ip_address("100.100.100.100").packed + struct.pack("!HH", 40001, 443)
    return SIG + bytes([0x21, 0x11]) + struct.pack("!H", len(a)) + a


def edge(method, path, body=None, cookie=None, csrf=False):
    data = json.dumps(body).encode() if body is not None else b""
    hdr = [f"{method} {path} HTTP/1.1", "Host: jetvo-test.ts.net", "Connection: close",
           "Content-Type: application/json", f"Content-Length: {len(data)}"]
    if cookie:
        hdr.append(f"Cookie: {cookie}")
    if csrf:
        hdr.append("X-Jetvo-CSRF: 1")
    s = socket.create_connection(EDGE, 5)
    s.sendall(ppv2(VISITOR) + ("\r\n".join(hdr) + "\r\n\r\n").encode() + data)
    buf = b""
    while (c := s.recv(65536)):
        buf += c
    s.close()
    head, _, rest = buf.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    cookies = [l.split(":", 1)[1].strip() for l in lines if l.lower().startswith("set-cookie")]
    return int(lines[0].split()[1]), cookies, rest.decode("utf-8", "replace")


def local(method, path, body=None, cookie=None):
    h = {"content-type": "application/json", "x-jetvo-csrf": "1", **({"cookie": cookie} if cookie else {})}
    req = urllib.request.Request(LOCAL + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers.get("set-cookie", ""), r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("set-cookie", ""), e.read().decode()


def attrs(cookie):
    return sorted({p.strip().split("=")[0].lower() for p in cookie.split(";")[1:]})


def code_prompt(why):
    try:
        c = input(f"\n  Enter a NEW 6-digit code from your authenticator ({why}): ").strip().replace(" ", "")
    except EOFError:
        return None
    return c if c.isdigit() and len(c) == 6 else None


results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))


body = {"user": os.environ.get("JETVO_ADMIN_USER", "admin"), "password": os.environ["JETVO_ADMIN_PASSWORD"]}
code, cookies, text = edge("POST", "/api/auth/login", body)
two_fa_on = "otp_required" in text

if not two_fa_on:
    check("public sign-in, account WITHOUT two-factor -> 403, no session", code == 403 and not cookies, f"{code}")
    c, ck, _ = local("POST", "/api/auth/login", body)
    check("local sign-in (password only) -> 200", c == 200, f"{c}")
    check("cookie HttpOnly + SameSite=Strict", "httponly" in attrs(ck) and "samesite=strict" in ck.lower(), str(attrs(ck)))
    sid = ck.split(";")[0]
    local("POST", "/api/auth/logout", {}, sid)
    check("session refused after logout", local("GET", "/api/workspaces", cookie=sid)[0] == 401)
    print("\nTwo-factor is OFF for this account. Enrol in Settings at http://127.0.0.1:7070, then run this again with -it.")
else:
    check("public sign-in, password only -> 401 otp_required, no session", code == 401 and not cookies, f"{code}")
    code, cookies, _ = edge("POST", "/api/auth/login", {**body, "otp": "000000"})
    check("public sign-in, wrong code -> 401, no session", code == 401 and not cookies, f"{code}")
    c = code_prompt("public sign-in")
    if c is None:
        check("a 6-digit code was entered", False, "no terminal: run with docker exec -it")
    else:
        code, cookies, _ = edge("POST", "/api/auth/login", {**body, "otp": c})
        ck = cookies[0] if cookies else ""
        check("public sign-in, password + valid code -> 200 and a session", code == 200 and bool(ck), f"{code}")
        check("public cookie is Secure + HttpOnly + SameSite=Strict",
              {"secure", "httponly", "samesite"} <= set(attrs(ck)) and "samesite=strict" in ck.lower(), str(attrs(ck)))
        sid = ck.split(";")[0]
        st, _, me = edge("GET", "/api/auth/me", cookie=sid)
        check("the session works through the proxy and reports two_factor: true",
              st == 200 and json.loads(me).get("two_factor") is True, f"{st}")
        code, cookies, _ = edge("POST", "/api/auth/login", {**body, "otp": c})
        check("the same code cannot be used twice", code == 401 and not cookies, f"{code}")
        st, _, _ = edge("POST", "/api/auth/logout", {}, cookie=sid, csrf=True)
        st2, _, _ = edge("GET", "/api/workspaces", cookie=sid)
        check("logout through the proxy ends the session (old cookie -> 401)", st == 200 and st2 == 401, f"{st} -> {st2}")
    lc, _, lt = local("POST", "/api/auth/login", body)
    check("local sign-in also asks for the code once two-factor is on", lc == 401 and "otp_required" in lt, f"{lc}")

print(f"\n{sum(results)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)

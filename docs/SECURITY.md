# Jetvo security: the public entry point

How Jetvo is meant to face the internet from the laptop profile (`deploy/compose.laptop.yml`). It is tested as
described below. **Tailscale Funnel is not turned on yet.**

```
visitor --HTTPS--> Tailscale Funnel (TLS ends here, PROXY protocol v2 added)
        --TCP--> 127.0.0.1:7081 --> HAProxy (proxy container) --edge network--> Jetvo :7070
```

| Port on this laptop | What | Who can reach it |
|---|---|---|
| `127.0.0.1:7081` | HAProxy, the **only** thing Funnel forwards to | processes on this laptop (Funnel) |
| `127.0.0.1:7070` | Jetvo direct, for local administration | processes on this laptop |
| `127.0.0.1:8000` | Flagsmith admin UI, **only** with `deploy/compose.laptop.flagsmith-admin.yml` | processes on this laptop |
| — | both PostgreSQL servers | Docker network only; never published |

## Client addresses and forwarding headers

- HAProxy accepts only connections that **start with a PROXY header**. Funnel writes it; a visitor can't. A plain
  connection is closed. (HAProxy also accepts the v1 text form. That is harmless: only local processes can
  reach `127.0.0.1:7081`.)
- HAProxy **deletes** every forwarding header the client sent: `Forwarded`, `X-Forwarded-*`, `X-Real-IP`,
  `X-Client-IP`, `CF-Connecting-IP` and `True-Client-IP`. It then writes `X-Forwarded-For` and `X-Real-IP` from the
  PROXY-protocol source address, and sets `X-Forwarded-Proto: https`.
- Jetvo believes forwarding headers **only from `JETVO_TRUSTED_PROXIES`**, an exact address list. In the laptop
  profile that is `10.77.70.10`, HAProxy's fixed address on the `edge` network. From any other peer the headers
  are ignored. Jetvo uses the **last** `X-Forwarded-For` entry, which is the one the proxy wrote. A value that
  isn't an IP address is ignored. Uvicorn's own header processing is off (`proxy_headers=False`), so it can't
  bypass this.
- The `edge` network is `internal` and holds only HAProxy and Jetvo. HAProxy's only other network is `ingress`,
  which exists only to publish `127.0.0.1:7081` and has no other containers on it. From inside the HAProxy
  container, Flagsmith and both databases can't be reached by name or by address. The container runs
  read-only, as the `haproxy` user, with all capabilities dropped.

## Sign-in protection

Nothing is locked; every delay is bounded.

| Layer | Rule |
|---|---|
| Per client (Jetvo) | 5 free failures, then 1 s, 2 s, 4 s … up to 5 min between attempts; reset by a successful sign-in, forgotten after 15 min. IPv6 clients are grouped per `/64`. |
| Per account (Jetvo) | after 10 failures from anywhere: at most one attempt every 0.5–2 s. A distributed guesser gets about 30 tries a minute; the real owner waits at most 2 s. |
| CPU / memory (Jetvo) | at most 4 password hashes at once (scrypt, 16 MB each); excess answers `503 Retry-After: 1` |
| Unknown accounts (Jetvo) | hashed against a dummy, so response time doesn't reveal which accounts exist |
| Per client (HAProxy) | 200 requests / 10 s overall; 30 / min on the sign-in, sign-up, invite and 2FA endpoints → `429` |

Throttled answers are `429` with `Retry-After`. Every attempt goes into the audit log with the real client address,
and proxied attempts are marked `via proxy`. Wrong two-factor codes count as failures.

## Two-factor

`JETVO_REQUIRE_2FA` (laptop default `proxied`):

- `proxied`: sign-in **through HAProxy** needs TOTP. An account without two-factor gets `403` after a correct
  password and no session. Sign-in at `http://127.0.0.1:7070` works with a password alone, so two-factor can be
  set up there before Funnel is opened.
- `all`: required everywhere. Make sure every account has enrolled first.
- `off`: each account decides for itself.

The bootstrap administrator's password is `JETVO_ADMIN_PASSWORD`. The automation token (`JETVO_ADMIN_TOKEN`)
isn't subject to two-factor, so treat it like a root password and never use it from a browser.

**Enrolling:** Settings → *Your account · two-factor sign-in* → *Set up two-factor*. The QR code is drawn in the
browser, so no outside service sees the secret. Scan it, enter the code, then *Turn on*.

**Lost authenticator (no recovery codes):** Jetvo has no recovery codes. The way back is on the server itself:
`docker exec -it jetvo-laptop-jetvo-1 jetvo reset-2fa <user>`. This turns two-factor off for that account, ends
its sessions and writes `2fa.reset` to the audit log. There is no HTTP route for it, so it can't be reached
through Funnel. Afterwards, sign in at `http://127.0.0.1:7070` and enrol again.

**Live check after enrolling:** `docker exec -it jetvo-laptop-jetvo-1 python /app/scripts/e2e_admin_2fa.py`. It
asks for one fresh code and checks: password alone → `401 otp_required`, wrong code → `401`, valid code → `200`
with a `Secure; HttpOnly; SameSite=Strict` cookie, the code can't be reused, and logout ends the session.

## Sessions

- The cookie is `jetvo_session`: `HttpOnly`, `SameSite=Strict`, `Path=/`, `Max-Age=43200` (12 h).
- `Secure` is set when `JETVO_COOKIE_SECURE=true`, when `JETVO_PUBLIC_URL` is `https://` (unless the secure
  setting is explicitly false), or when the request came over HTTPS through the trusted proxy.
- Sessions are stored server-side as SHA-256 hashes. Logout deletes the row, so the cookie stops working at once.
  Expired rows are refused and cleaned up.
- Every unsafe request needs the `X-Jetvo-CSRF: 1` header, which a cross-site form can't send.

## Health endpoints

| Route | Auth | Body |
|---|---|---|
| `GET /api/live` | public | `{"ok": true}`: the process is serving |
| `GET /api/ready` | public | `{"ready": true\|false}` (200 / 503): the HA leader |
| `GET /api/health` | public | `{"status":"ok"}` **200** or `{"status":"not_ok"}` **503**, `Cache-Control: no-store`. Fails closed: an exception gives `not_ok`, never a stack trace. |
| `GET /api/health/details` | Jetvo administrator / automation token | database, watch errors, HA role, workspace counts |

## Tailscale Funnel (when the checks above pass)

Tailscale isn't installed on this laptop yet, so the CLI version couldn't be checked here. The flags below are from
the [official reference](https://tailscale.com/kb/1311/tailscale-funnel), validated 26 Jan 2026, for clients
**1.52 or later**. After installing, confirm `tailscale version` is at least 1.52 and that `tailscale funnel --help`
lists `--proxy-protocol` and `--tls-terminated-tcp`.

```powershell
tailscale version
tailscale funnel --bg --proxy-protocol=2 --tls-terminated-tcp=443 tcp://127.0.0.1:7081   # turn on
tailscale funnel status                                                                    # inspect
tailscale funnel reset                                                                     # turn off (all Funnel/Serve config)
```

Before running it, set these in `.env` and apply them with
`docker compose -f deploy/compose.laptop.yml --env-file .env up -d`:

```ini
JETVO_LAPTOP_PUBLIC_URL=https://<your machine>.<your tailnet>.ts.net
JETVO_LAPTOP_COOKIE_SECURE=true
```

Then: enable two-factor for the administrator at `http://127.0.0.1:7070` (Settings → two-factor), and confirm
that a public sign-in asks for the code. **Never** point Funnel at 7070, 8000 or 5432. Its target is always
`tcp://127.0.0.1:7081`.

## Tests

- Unit: `tests/test_public_entry.py`
- Live, from outside the stack, speaking PROXY v2 to `127.0.0.1:7081` like Funnel: `scripts/e2e_edge.py`
- Live, as the real administrator: `scripts/e2e_admin_2fa.py`. Run it inside the Jetvo container; it prints no
  secrets.
- Network isolation: `scripts/edge_isolation.sh`. Pipe it into the proxy container.

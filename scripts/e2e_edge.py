"""Live checks of the public entry point, speaking to HAProxy exactly as Tailscale Funnel does: a TCP connection
that starts with a PROXY protocol v2 header carrying the visitor's address, then plain HTTP (TLS already ended).
No business requests are made: only sign-in attempts with a wrong password, health, and unauthenticated routes."""

import ipaddress
import json
import os
import socket
import struct
import sys

HOST, PORT = os.environ.get("EDGE_HOST", "host.docker.internal"), int(os.environ.get("EDGE_PORT", "7081"))
SIG = b"\r\n\r\n\x00\r\nQUIT\n"
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))


def ppv2(src: str, sport: int = 40000, dst: str = "100.100.100.100", dport: int = 443) -> bytes:
    s, d = ipaddress.ip_address(src), ipaddress.ip_address(dst)
    if s.version == 4:
        addr = s.packed + d.packed + struct.pack("!HH", sport, dport)
        fam = 0x11                                   # AF_INET, STREAM
    else:
        d6 = d if d.version == 6 else ipaddress.IPv6Address("::ffff:" + str(d))
        addr = s.packed + d6.packed + struct.pack("!HH", sport, dport)
        fam = 0x21                                   # AF_INET6, STREAM
    return SIG + bytes([0x21, fam]) + struct.pack("!H", len(addr)) + addr


def http(method, path, body=None, headers=None, proxy_src="203.0.113.10", raw_prefix=None):
    data = json.dumps(body).encode() if body is not None else b""
    h = {"Host": "jetvo-test.ts.net", "Connection": "close", "Content-Type": "application/json",
         "Content-Length": str(len(data)), **(headers or {})}
    req = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in h.items()) + "\r\n"
    s = socket.create_connection((HOST, PORT), 5)
    s.settimeout(10)
    try:
        if raw_prefix is not None:
            s.sendall(raw_prefix)
        elif proxy_src:
            s.sendall(ppv2(proxy_src))
        s.sendall(req.encode() + data)
        buf = b""
        while True:
            try:
                chunk = s.recv(65536)
            except (ConnectionResetError, socket.timeout):
                break
            if not chunk:
                break
            buf += chunk
    finally:
        s.close()
    if not buf:
        return None, {}, ""
    head, _, rest = buf.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    code = int(lines[0].split()[1])
    hdrs = {}
    for ln in lines[1:]:
        k, _, v = ln.partition(":")
        hdrs.setdefault(k.strip().lower(), []).append(v.strip())
    return code, hdrs, rest.decode("utf-8", "replace")


BAD = {"user": "admin", "password": "definitely-not-the-password"}
mode = sys.argv[1] if len(sys.argv) > 1 else "all"

if mode in ("all", "basic"):
    code, h, body = http("GET", "/api/health")
    check("health via PROXY v2 -> 200 {\"status\":\"ok\"}", code == 200 and json.loads(body) == {"status": "ok"}, f"{code} {body}")
    check("public health is not cacheable", h.get("cache-control") == ["no-store"])
    check("HSTS + nosniff + frame-deny added, Server header removed",
          "strict-transport-security" in h and h.get("x-frame-options") == ["DENY"] and "server" not in h)
    code, _, body = http("GET", "/api/health/details")
    check("health details via proxy without sign-in -> 401", code == 401, f"{code}")
    code, _, body = http("GET", "/api/ready")
    check("ready is status-only", code == 200 and json.loads(body) == {"ready": True}, body)

    code, _, _ = http("GET", "/api/health", proxy_src=None)
    check("plain HTTP without a PROXY header is refused", code is None or code >= 400, f"{code}")
    code, _, _ = http("GET", "/api/health", raw_prefix=b"PROXY TCP4 1.2.3.4 5.6.7.8 1 2\r\n")
    print(f"INFO  PROXY v1 header -> {code}. HAProxy's accept-proxy takes v1 and v2. Harmless: Funnel writes the "
          "header itself (a visitor cannot), and only processes on this laptop can reach 127.0.0.1:7081.")

    # A visitor cannot pick another backend: whatever the Host header, the only backend is Jetvo
    code, _, body = http("GET", "/api/v1/organisations/", headers={"Host": "flagsmith:8000"})
    check("Host: flagsmith:8000 is still answered by Jetvo (401), not Flagsmith", code == 401 and "sign in to Jetvo" in body,
          f"{code}")

if mode in ("all", "ip"):
    code, _, _ = http("POST", "/api/auth/login", BAD, proxy_src="198.51.100.77",
                      headers={"X-Forwarded-For": "9.9.9.9", "X-Real-IP": "9.9.9.9", "Forwarded": "for=9.9.9.9",
                               "X-Forwarded-Proto": "http"})
    check("wrong password with spoofed forwarding headers -> 401", code == 401, f"{code}")

if mode in ("all", "throttle"):
    codes_a = [http("POST", "/api/auth/login", BAD, proxy_src="198.51.100.21")[0] for _ in range(7)]
    check("client A: 5 wrong passwords answered, then 429 (progressive delay)",
          codes_a[:5] == [401] * 5 and 429 in codes_a[5:], str(codes_a))
    code, h, _ = http("POST", "/api/auth/login", BAD, proxy_src="198.51.100.21")
    check("429 carries Retry-After", code == 429 and "retry-after" in h, f"{code} {h.get('retry-after')}")
    code_b = http("POST", "/api/auth/login", BAD, proxy_src="198.51.100.22")[0]
    check("client B (different address, same account) is not blocked by A", code_b == 401, f"{code_b}")
    code_v6 = http("POST", "/api/auth/login", BAD, proxy_src="2001:db8:77::5")[0]
    check("IPv6 client through PROXY v2 is handled", code_v6 == 401, f"{code_v6}")

ok = all(r for _, r in results)
print(f"\n{sum(r for _, r in results)}/{len(results)} checks passed")
sys.exit(0 if ok else 1)

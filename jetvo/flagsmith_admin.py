"""Thin client for the self-hosted Flagsmith Admin API (v1)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import httpx


class FlagsmithError(RuntimeError):
    pass


class FlagsmithAdmin:
    def __init__(self, base_url: str, token: str | None = None, timeout: float = 15, token_type: str = "token") -> None:
        self.base = base_url.rstrip("/").removesuffix("/api/v1") + "/api/v1"
        self.http = httpx.Client(timeout=timeout)
        self.token = token
        self.token_type = token_type   # "token" (user API token) or "api-key" (organisation API key)

    # ---- low level -------------------------------------------------------
    def _h(self) -> dict[str, str]:
        if not self.token:
            return {}
        return {"Authorization": f"Api-Key {self.token}" if self.token_type == "api-key" else f"Token {self.token}"}

    def _req(self, method: str, path: str, **kw: Any) -> Any:
        r = self.http.request(method, f"{self.base}{path}", headers=self._h(), **kw)
        if r.status_code >= 400:
            raise FlagsmithError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else None

    def wait_healthy(self, timeout_s: float = 180) -> None:
        root = self.base.removesuffix("/api/v1")
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            try:
                if self.http.get(f"{root}/health", timeout=3).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(2)
        raise FlagsmithError(f"Flagsmith at {root} not healthy after {timeout_s}s")

    # ---- auth ------------------------------------------------------------
    def login_or_register(self, email: str, password: str) -> str:
        r = self.http.post(f"{self.base}/auth/login/", json={"email": email, "password": password})
        if r.status_code != 200:
            reg = self.http.post(
                f"{self.base}/auth/users/",
                json={
                    "email": email, "password": password, "re_password": password,
                    "first_name": "Jetvo", "last_name": "Admin", "sign_up_type": "NO_INVITE",
                },
            )
            if reg.status_code >= 400:
                raise FlagsmithError(f"register failed: {reg.status_code} {reg.text[:300]}")
            r = self.http.post(f"{self.base}/auth/login/", json={"email": email, "password": password})
        if r.status_code != 200:
            raise FlagsmithError(f"login failed: {r.status_code} {r.text[:300]}")
        self.token = r.json()["key"]
        return self.token

    # ---- get-or-create helpers ------------------------------------------
    @staticmethod
    def _items(data: Any) -> list[dict]:
        return data["results"] if isinstance(data, dict) and "results" in data else data

    def ensure_org(self, name: str) -> int:
        for o in self._items(self._req("GET", "/organisations/")):
            if o["name"] == name:
                return o["id"]
        return self._req("POST", "/organisations/", json={"name": name})["id"]

    def ensure_project(self, org: int, name: str) -> int:
        for p in self._items(self._req("GET", "/projects/", params={"organisation": org})):
            if p["name"] == name:
                return p["id"]
        return self._req("POST", "/projects/", json={"name": name, "organisation": org})["id"]

    def ensure_environment(self, project: int, name: str) -> str:
        for e in self._items(self._req("GET", "/environments/", params={"project": project})):
            if e["name"] == name:
                return e["api_key"]
        return self._req("POST", "/environments/", json={"name": name, "project": project})["api_key"]

    def ensure_server_key(self, env_key: str, name: str = "jetvo") -> str:
        for k in self._items(self._req("GET", f"/environments/{env_key}/api-keys/")):
            if k["name"] == name and k.get("active", True):
                return k["key"]
        return self._req("POST", f"/environments/{env_key}/api-keys/", json={"name": name})["key"]

    def ensure_feature(self, project: int, name: str, default_enabled: bool = True) -> int:
        for f in self._items(self._req("GET", f"/projects/{project}/features/", params={"search": name})):
            if f["name"] == name:
                return f["id"]
        return self._req(
            "POST", f"/projects/{project}/features/",
            json={"name": name, "default_enabled": default_enabled},
        )["id"]

    # ---- discovery (onboarding: connect an existing Flagsmith) ---------------
    def projects(self) -> list[dict[str, Any]]:
        return [{"id": p["id"], "name": p["name"], "organisation": p.get("organisation")}
                for p in self._items(self._req("GET", "/projects/"))]

    def environments(self, project: int) -> list[dict[str, Any]]:
        return [{"name": e["name"], "api_key": e["api_key"]}
                for e in self._items(self._req("GET", "/environments/", params={"project": project}))]

    def features(self, project: int) -> list[dict[str, Any]]:
        return [{"id": f["id"], "name": f["name"], "default_enabled": f.get("default_enabled")}
                for f in self._items(self._req("GET", f"/projects/{project}/features/", params={"page_size": 999}))]

    # ---- flag state ------------------------------------------------------
    def _feature_state(self, env_key: str, feature_id: int) -> dict:
        res = self._items(self._req("GET", f"/environments/{env_key}/featurestates/", params={"feature": feature_id}))
        env_level = [s for s in res if s.get("identity") is None and s.get("feature_segment") is None]
        if not env_level:
            raise FlagsmithError(f"no environment feature state for feature {feature_id}")
        return env_level[0]

    def get_flag(self, env_key: str, feature_id: int) -> bool:
        return bool(self._feature_state(env_key, feature_id)["enabled"])

    def flag_state(self, env_key: str, feature_id: int) -> dict[str, Any]:
        """Configured state as recorded by Flagsmith (the 'requested' side of the evidence)."""
        fs = self._feature_state(env_key, feature_id)
        return {"enabled": bool(fs["enabled"]), "feature_state_id": fs.get("id"), "updated_at": fs.get("updated_at")}

    def set_flag(self, env_key: str, feature_id: int, enabled: bool) -> None:
        fs = self._feature_state(env_key, feature_id)
        self._req("PATCH", f"/environments/{env_key}/featurestates/{fs['id']}/", json={"enabled": enabled})

    def feature_id(self, project: int, name: str) -> int:
        for f in self._items(self._req("GET", f"/projects/{project}/features/", params={"search": name})):
            if f["name"] == name:
                return f["id"]
        raise FlagsmithError(f"feature {name!r} not found in project {project}")


# ---- shared state file written by `jetvo bootstrap` ----------------------
def load_state(path: str | os.PathLike | None = None) -> dict[str, Any]:
    p = Path(path or os.environ.get("JETVO_STATE_FILE", "flagsmith.json"))
    return json.loads(p.read_text())


def save_state(path: str | os.PathLike, state: dict[str, Any]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, indent=2))


def bootstrap(
    flagsmith_url: str,
    out: str,
    email: str | None = None,
    password: str | None = None,
    flags: tuple[str, ...] = ("payments_v2",),
) -> dict[str, Any]:
    """Idempotently create org/project/env/server key/flags on a fresh self-hosted Flagsmith.

    Flags are only forced ON the first time (no state file yet), so restarting containers never
    silently re-enables a kill switch an operator has turned off.
    The admin credentials come from FLAGSMITH_ADMIN_EMAIL / FLAGSMITH_ADMIN_PASSWORD (see scripts/init-env).
    """
    email = email or os.environ.get("FLAGSMITH_ADMIN_EMAIL")
    password = password or os.environ.get("FLAGSMITH_ADMIN_PASSWORD")
    if not (email and password):
        raise FlagsmithError("set FLAGSMITH_ADMIN_EMAIL and FLAGSMITH_ADMIN_PASSWORD (run scripts/init-env to generate them)")
    first_run = not Path(out).exists()
    fs = FlagsmithAdmin(flagsmith_url)
    fs.wait_healthy()
    token = fs.login_or_register(email, password)
    org = fs.ensure_org("Jetvo Demo")
    project = fs.ensure_project(org, "Payments")
    env_key = fs.ensure_environment(project, "Production")
    server_key = fs.ensure_server_key(env_key)
    feature_ids = {name: fs.ensure_feature(project, name) for name in flags}
    if first_run:  # demo starts with the risky feature ON
        for fid in feature_ids.values():
            fs.set_flag(env_key, fid, True)
    state = {
        "flagsmith_url": flagsmith_url,
        "token": token,
        "organisation": org,
        "project": project,
        "environment_key": env_key,
        "server_key": server_key,
        "features": feature_ids,
    }
    save_state(out, state)
    return state

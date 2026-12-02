"""
Tiny helper around the Superset REST API, shared by bootstrap.py and benchmark.py.

Superset's API docs are served by your own instance at
http://localhost:8088/swagger/v1 once the stack is running.
"""
import os
import time

import requests

SUPERSET_URL = os.getenv("SUPERSET_URL", "http://superset:8088")
# Superset's JWT access tokens expire after 15 minutes (JWT_ACCESS_TOKEN_EXPIRES).
# Long benchmarks log in again before that, outside the timed section.
TOKEN_REFRESH_SECONDS = 10 * 60


class SupersetClient:
    def __init__(self, url=SUPERSET_URL):
        self.url = url.rstrip("/")
        self.s = requests.Session()
        self._creds = None
        self._login_time = 0.0

    # ---------------------------------------------------------------- auth
    def wait_until_healthy(self, timeout=300):
        """Poll /health until the web server answers (it takes ~30s to boot)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self.s.get(f"{self.url}/health", timeout=5).ok:
                    return
            except requests.ConnectionError:
                pass
            print("  waiting for Superset web server...")
            time.sleep(5)
        raise RuntimeError(f"Superset at {self.url} did not become healthy")

    def login(self, username, password):
        """Get a JWT access token, then a CSRF token (needed for POST/PUT/DELETE)."""
        self._creds = (username, password)
        self.s.headers.pop("Authorization", None)
        r = self.s.post(f"{self.url}/api/v1/security/login", json={
            "username": username, "password": password,
            "provider": "db", "refresh": True,
        })
        r.raise_for_status()
        self.s.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
        csrf = self.get("/api/v1/security/csrf_token/")["result"]
        # The CSRF token is tied to the session cookie that requests.Session keeps for us.
        self.s.headers["X-CSRFToken"] = csrf
        self.s.headers["Referer"] = self.url
        self._login_time = time.time()

    def ensure_fresh(self):
        """Log in again if the token is close to expiring. Call this before a
        timed request so a re-login never lands inside a measurement."""
        if self._creds and time.time() - self._login_time > TOKEN_REFRESH_SECONDS:
            self.login(*self._creds)

    # ---------------------------------------------------------------- HTTP verbs
    def _check(self, r):
        if not r.ok:
            raise RuntimeError(f"{r.request.method} {r.url} -> {r.status_code}: {r.text[:2000]}")
        return r

    def _send(self, method, path, **kw):
        r = self.s.request(method, self.url + path, **kw)
        # Safety net: token expired anyway -> log in again and retry once
        if r.status_code == 401 and self._creds and "expired" in r.text.lower():
            self.login(*self._creds)
            r = self.s.request(method, self.url + path, **kw)
        return self._check(r)

    def get(self, path, **kw):
        return self._send("GET", path, **kw).json()

    def get_raw(self, path, **kw):
        return self._send("GET", path, **kw)

    def post(self, path, payload):
        return self._send("POST", path, json=payload).json()

    def put(self, path, payload):
        return self._send("PUT", path, json=payload).json()

    def delete(self, path):
        return self._send("DELETE", path)

    # ---------------------------------------------------------------- listing helpers
    def list_all(self, resource):
        """Return every object of a resource (database, dataset, chart, dashboard).

        The `q` parameter uses Rison (a compact JSON-like encoding Superset requires).
        """
        out, page = [], 0
        while True:
            res = self.get(f"/api/v1/{resource}/", params={"q": f"(page:{page},page_size:100)"})
            out += res["result"]
            if len(out) >= res["count"] or not res["result"]:
                return out
            page += 1

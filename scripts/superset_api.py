"""
Tiny helper around the Superset REST API, shared by bootstrap.py and benchmark.py.

Superset's API docs are served by your own instance at
http://localhost:8088/swagger/v1 once the stack is running.
"""
import os
import time

import requests

SUPERSET_URL = os.getenv("SUPERSET_URL", "http://superset:8088")


class SupersetClient:
    def __init__(self, url=SUPERSET_URL):
        self.url = url.rstrip("/")
        self.s = requests.Session()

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

    # ---------------------------------------------------------------- HTTP verbs
    def _check(self, r):
        if not r.ok:
            raise RuntimeError(f"{r.request.method} {r.url} -> {r.status_code}: {r.text[:2000]}")
        return r

    def get(self, path, **kw):
        return self._check(self.s.get(self.url + path, **kw)).json()

    def get_raw(self, path, **kw):
        return self._check(self.s.get(self.url + path, **kw))

    def post(self, path, payload):
        return self._check(self.s.post(self.url + path, json=payload)).json()

    def put(self, path, payload):
        return self._check(self.s.put(self.url + path, json=payload)).json()

    def delete(self, path):
        return self._check(self.s.delete(self.url + path))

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

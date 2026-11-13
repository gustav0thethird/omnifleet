"""Omnigent API client: the board acts as one identity (OMNIGENT_ACT_AS)."""

import base64
import hashlib
import hmac
import json
import time

from .httpclient import request_json


def _b64url(b):
    return base64.urlsafe_b64encode(b if isinstance(b, bytes) else b.encode()).rstrip(b"=").decode()


def bearer(user, secret_hex, now=None):
    """A 5-minute HS256 bearer in the server's session-JWT format (oidc mode)."""
    now = int(now if now is not None else time.time())
    head = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")))
    body = _b64url(json.dumps({"sub": user, "iat": now, "exp": now + 300, "provider": "oidc"}, separators=(",", ":")))
    sig = hmac.new(bytes.fromhex(secret_hex), f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{_b64url(sig)}"


class Omnigent:
    def __init__(self, base_url, act_as, mode="header", header="X-Forwarded-Email", session_secret=""):
        self.base = base_url.rstrip("/")
        self.who, self.mode, self.header, self.secret = act_as, mode, header, session_secret

    def _auth(self):
        if not self.who:
            raise RuntimeError("OMNIGENT_ACT_AS is not set")
        if self.mode == "oidc":
            if not self.secret:
                raise RuntimeError("OMNIGENT_SESSION_SECRET is not set (oidc mode)")
            return {"Authorization": f"Bearer {bearer(self.who, self.secret)}"}
        return {self.header: self.who}

    def call(self, method, path, body=None):
        return request_json(method, self.base + path, self._auth(), body)

    def healthy(self):
        try:
            request_json("GET", self.base + "/health", timeout=5)
            return True
        except Exception:
            return False

    def agent_for(self, harness):
        """Built-in agent id for a harness: 'claude' -> claude-native, 'opencode' -> opencode-native."""
        j = self.call("GET", "/v1/agents")
        lst = j if isinstance(j, list) else (j or {}).get("data", [])
        want = "opencode-native" if harness == "opencode" else "claude-native"
        for a in lst:
            if a.get("harness") == want:
                return a["id"]
        raise RuntimeError(f"no Omnigent agent with harness {want}")

    def find_task(self, name):
        j = self.call("GET", "/v1/scheduled-tasks")
        lst = j if isinstance(j, list) else (j or {}).get("scheduled_tasks", [])
        return next((t for t in lst if t.get("name") == name), None)

    def create_task(self, name, prompt, agent_id, max_cost_usd, harness, model=None):
        body = {
            "name": name,
            "prompt": prompt,
            # Omnigent only accepts schedules that fire at least twice: the second firing
            # is a year out, and the task is paused right after the first manual run.
            "rrule": "FREQ=YEARLY;COUNT=2",
            "agent_id": agent_id,
            "execution_target": "managed_sandbox",
            "max_cost_usd": max_cost_usd,
        }
        if harness == "claude":
            body["permission_mode"] = "bypassPermissions"
        if model:
            body["model_override"] = model
        return self.call("POST", "/v1/scheduled-tasks", body)

    def run_task(self, task_id):
        self.call("POST", f"/v1/scheduled-tasks/{task_id}/run")
        try:
            self.call("PATCH", f"/v1/scheduled-tasks/{task_id}", {"state": "paused"})
        except Exception:
            pass

    def get_task(self, task_id):
        return self.call("GET", f"/v1/scheduled-tasks/{task_id}")

    def items(self, conversation, limit=30):
        return self.call("GET", f"/v1/sessions/{conversation}/items?limit={limit}&order=desc")

    def end_session(self, conversation):
        """Ending the session terminates its sandbox Job (keep_warm_s only stops the runner process)."""
        try:
            self.call("DELETE", f"/v1/sessions/{conversation}")
        except Exception:
            pass

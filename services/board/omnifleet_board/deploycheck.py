"""Post-merge deploy verification. After the default-branch pipeline is green, a repo with an
entry in BOARD_DEPLOY_CHECKS is watched until what it deploys is really up:
  1. (optional, Argo CD) the application is Synced + Healthy at a revision that contains the merge,
  2. the Deployment's rollout is complete with all replicas ready (image tagged with the merge sha,
     or its current ReplicaSet created after the merge),
  3. the optional smoke URL answers 2xx.
Read-only against the in-cluster Kubernetes API (the chart grants get/list on deployments,
replicasets, pods, events in the namespaces listed in board.deployChecks.readNamespaces).

BOARD_DEPLOY_CHECKS = {"group/repo": [{"workload": "myapp", "namespace": "myapp", "url": "/healthz", "argoApp": "myapp"}]}
A relative url is resolved against http://<workload>.<namespace>.svc.cluster.local[:port].
"""

import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request

SA = "/var/run/secrets/kubernetes.io/serviceaccount"


def short(s, n=160):
    return re.sub(r"\s+", " ", str(s))[:n]


def targets_for(repo, raw):
    try:
        lst = (json.loads(raw or "{}")).get(repo, [])
    except ValueError:
        return []
    return [t for t in lst if isinstance(t, dict) and t.get("workload") and t.get("namespace")] if isinstance(lst, list) else []


class KubeError(RuntimeError):
    def __init__(self, path, code):
        super().__init__(f"kube {path.split('?')[0]}: {code}")
        self.code = code


class Kube:
    def __init__(self, api=None, token=None):
        self.api = (api or os.environ.get("BOARD_KUBE_API") or "https://kubernetes.default.svc").rstrip("/")
        self._token = token
        self.ctx = ssl.create_default_context(cafile=f"{SA}/ca.crt") if os.path.exists(f"{SA}/ca.crt") else None

    def token(self):
        if self._token is not None:
            return self._token
        try:
            return open(f"{SA}/token").read().strip()
        except OSError:
            return ""

    def get(self, path):
        return self._call("GET", path)

    def post(self, path, body):
        return self._call("POST", path, body)

    def _call(self, method, path, body=None):
        headers = {"Authorization": f"Bearer {self.token()}", "Accept": "application/json"}
        data = None
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        req = urllib.request.Request(self.api + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15, context=self.ctx) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise KubeError(path, e.code) from None


def _sel(m):
    import urllib.parse

    return urllib.parse.quote(",".join(f"{k}={v}" for k, v in (m or {}).items()))


def pod_trouble(kube, t, d):
    out = []
    try:
        sel = d.get("spec", {}).get("selector", {}).get("matchLabels")
        for p in kube.get(f"/api/v1/namespaces/{t['namespace']}/pods?labelSelector={_sel(sel)}").get("items", []):
            for c in p.get("status", {}).get("containerStatuses", []):
                w = c.get("state", {}).get("waiting", {}).get("reason")
                term = c.get("lastState", {}).get("terminated")
                if w or (not c.get("ready") and term):
                    out.append(f"pod {p['metadata']['name']}/{c['name']}: {w or 'not ready'}" + (f" (last exit {term.get('reason', '')})" if term else ""))
    except Exception:
        pass
    try:
        for e in kube.get(f"/api/v1/namespaces/{t['namespace']}/events").get("items", []):
            if e.get("type") == "Warning" and e.get("involvedObject", {}).get("name", "").startswith(t["workload"]):
                out.append(f"event {e.get('reason')}: {short(e.get('message', ''))}")
    except Exception:
        pass
    return f" Pods/events: {'; '.join(out[-4:])}." if out else ""


def check_target(kube, t, merge_sha, merged_at_ms, contains=None, argo_ns="argocd"):
    """-> (state ok|wait|failed, reason)"""
    name, sha = t.get("argoApp") or t["workload"], merge_sha.lower()
    d = kube.get(f"/apis/apps/v1/namespaces/{t['namespace']}/deployments/{t['workload']}")
    images = [c.get("image", "") for c in d.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])]
    contains_merge, via = False, ""
    app = None
    if t.get("argoApp"):
        app = kube.get(f"/apis/argoproj.io/v1alpha1/namespaces/{t.get('argoNamespace') or argo_ns}/applications/{t['argoApp']}")
        rev = app.get("status", {}).get("sync", {}).get("revision", "").lower()
        if rev and (rev.startswith(sha[:7]) or sha.startswith(rev[:7])):
            contains_merge, via = True, f"revision {rev[:8]}"
    if not contains_merge and any(sha[:8] in i.lower() for i in images):
        contains_merge, via = True, "image tag"
    if not contains_merge and contains:
        for i in images:
            tag = i.split(":")[-1].lower()
            if re.fullmatch(r"[0-9a-f]{7,40}", tag):
                try:
                    if contains(tag, sha):
                        contains_merge, via = True, f"image {tag} (built from a later commit that includes the merge)"
                except Exception:
                    pass
                break
    if not contains_merge:
        rev_no = d.get("metadata", {}).get("annotations", {}).get("deployment.kubernetes.io/revision")
        try:
            rss = kube.get(
                f"/apis/apps/v1/namespaces/{t['namespace']}/replicasets?labelSelector={_sel(d.get('spec', {}).get('selector', {}).get('matchLabels'))}"
            )
        except Exception:
            rss = {}
        for r in rss.get("items", []):
            if r.get("metadata", {}).get("annotations", {}).get("deployment.kubernetes.io/revision") == rev_no:
                ts = r.get("metadata", {}).get("creationTimestamp")
                if ts and time.mktime(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")) - time.timezone >= merged_at_ms / 1000:
                    contains_merge, via = True, "rollout started after the merge"
    if app is not None:
        st = app.get("status", {})
        op = st.get("operationState", {})
        health, sync = st.get("health", {}).get("status"), st.get("sync", {}).get("status")
        if op.get("phase") in ("Failed", "Error"):
            return "failed", f"{name}: Argo sync {op['phase']}: {short(op.get('message', ''))}"
        errs = [c for c in st.get("conditions", []) if str(c.get("type", "")).endswith("Error")]
        if errs:
            return "failed", f"{name}: Argo condition " + "; ".join(f"{c['type']}: {short(c.get('message', ''))}" for c in errs)
        if contains_merge and health == "Degraded":
            return "failed", f"{name}: Argo health Degraded: {short(st.get('health', {}).get('message', 'no message'))}.{pod_trouble(kube, t, d)}"
    stuck = next((c for c in d.get("status", {}).get("conditions", []) if c.get("type") == "Progressing" and c.get("status") == "False"), None)
    if contains_merge and stuck:
        return "failed", f"{t['workload']}: rollout stuck, {stuck.get('reason')}: {short(stuck.get('message', ''))}.{pod_trouble(kube, t, d)}"
    if app is not None and not (sync == "Synced" and health == "Healthy"):
        return "wait", f"{name}: Argo is {sync}/{health}"
    if not contains_merge:
        return "wait", f"{name}: what is deployed does not contain the merge {sha[:8]} yet"
    want = d.get("spec", {}).get("replicas", 1)
    s = d.get("status", {})
    done = (
        s.get("observedGeneration", 0) >= d.get("metadata", {}).get("generation", 0)
        and want > 0
        and all(s.get(k) == want for k in ("updatedReplicas", "replicas", "readyReplicas", "availableReplicas"))
    )
    if not done:
        return "wait", f"{t['workload']}: rollout incomplete ({s.get('readyReplicas', 0)}/{want} ready).{pod_trouble(kube, t, d)}"
    if t.get("url"):
        url = (
            t["url"]
            if re.match(r"^https?://", t["url"])
            else (
                f"http://{t['workload']}.{t['namespace']}.svc.cluster.local"
                + (f":{t['port']}" if t.get("port") else "")
                + ("" if t["url"].startswith("/") else "/")
                + t["url"]
            )
        )
        try:
            code = urllib.request.urlopen(url, timeout=10).status
        except urllib.error.HTTPError as e:
            code = e.code
        except Exception as e:
            code = short(e, 80)
        if not isinstance(code, int) or not 200 <= code < 300:
            return "wait", f"smoke {url} answered {code}"
    return "ok", f"{name} up ({via}), {t['workload']} {want}/{want} ready" + (f", smoke {t['url']} 2xx" if t.get("url") else "")


def check_deploy(kube, targets, merge_sha, merged_at_ms, started_ms, wait_ms, contains=None, argo_ns="argocd"):
    """All targets of a repo. 'failed' as soon as one is definitely broken; past the deadline 'wait' counts as failed."""
    vs = []
    for t in targets:
        try:
            vs.append(check_target(kube, t, merge_sha, merged_at_ms, contains, argo_ns))
        except Exception as e:
            vs.append(("wait", f"{t.get('argoApp') or t['workload']}: {short(e, 120)}"))
    bad = [r for s, r in vs if s == "failed"]
    if bad:
        return "failed", " | ".join(bad)
    waiting = [r for s, r in vs if s == "wait"]
    if not waiting:
        return "ok", " | ".join(r for _, r in vs)
    if time.time() * 1000 - started_ms >= wait_ms:
        return "failed", f"not up {round(wait_ms / 60000)} min after the pipeline passed: {' | '.join(waiting)}"
    return "wait", " | ".join(waiting)

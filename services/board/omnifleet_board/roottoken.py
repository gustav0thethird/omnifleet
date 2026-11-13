"""The board's root token, seeded on first start like Vault's initial root token or a package registry's first admin
password: generated once into a Kubernetes Secret, never overwritten, read back on every start.

Rotate it by deleting the Secret and restarting the board.
"""

import base64
import secrets

from .deploycheck import SA, KubeError

KEY = "BOARD_ADMIN_TOKEN"


def namespace():
    try:
        with open(f"{SA}/namespace") as f:
            return f.read().strip()
    except OSError:
        return ""


def _read(kube, path):
    data = (kube.get(path).get("data") or {}).get(KEY)
    if not data:
        raise SystemExit(f"Secret {path.rsplit('/', 1)[-1]} has no {KEY}: add it or delete the Secret to have one generated")
    return base64.b64decode(data).decode().strip()


def seed(kube, ns, name, log=print):
    """Return the root token in Secret ns/name, creating the Secret with a new token if it is missing."""
    path = f"/api/v1/namespaces/{ns}/secrets/{name}"
    try:
        tok = _read(kube, path)
        log(f"root token: using Secret {ns}/{name} (key {KEY})")
        return tok
    except KubeError as e:
        if e.code != 404:
            raise
    tok = secrets.token_urlsafe(32)
    body = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "namespace": ns, "labels": {"app.kubernetes.io/name": "factory-board", "app.kubernetes.io/component": "root-token"}},
        "type": "Opaque",
        "stringData": {KEY: tok},
    }
    try:
        kube.post(f"/api/v1/namespaces/{ns}/secrets", body)
    except KubeError as e:
        if e.code != 409:  # another replica or a restart won the race: use theirs
            raise
        return _read(kube, path)
    log(f"root token: generated into Secret {ns}/{name} (key {KEY}). Read it with:")
    log(f"  kubectl -n {ns} get secret {name} -o jsonpath='{{.data.{KEY}}}' | base64 -d")
    return tok

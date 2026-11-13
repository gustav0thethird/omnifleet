"""Tiny JSON-over-HTTP client (urllib), so the service needs no third-party packages."""

import json
import urllib.error
import urllib.request


class HttpError(Exception):
    def __init__(self, method, url, status, body=""):
        super().__init__(f"{method} {url.split('?')[0]}: {status} {body[:200]}")
        self.status = status


def request_json(method, url, headers=None, body=None, timeout=30):
    data = None if body is None else json.dumps(body).encode()
    h = {"Accept": "application/json", **(headers or {})}
    if data is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raise HttpError(method, url, e.code, e.read().decode("utf-8", "replace")) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise HttpError(method, url, 0, str(e)) from None

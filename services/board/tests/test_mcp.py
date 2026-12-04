"""The MCP endpoint: a session as an MCP client runs it, over real HTTP."""

import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from omnifleet_board.server import make_handler

from .fakes import make
from .test_http_providers import ADMIN


def rpc(base, msg, token=ADMIN, method="POST"):
    req = urllib.request.Request(
        base + "/api/mcp",
        method=method,
        data=None if msg is None else json.dumps(msg).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **({"Authorization": f"Bearer {token}"} if token else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def call(base, name, args=None, mid=9):
    c, r = rpc(base, {"jsonrpc": "2.0", "id": mid, "method": "tools/call", "params": {"name": name, "arguments": args or {}}})
    assert c == 200, (c, r)
    return r["result"]


class McpEndpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = make()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.f, cls.f.cfg))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def test_handshake_and_tool_list(self):
        c, r = rpc(
            self.base,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
            },
        )
        self.assertEqual((c, r["result"]["protocolVersion"], r["result"]["serverInfo"]["name"]), (200, "2025-06-18", "omnifleet"))
        self.assertIn("tools", r["result"]["capabilities"])
        self.assertEqual(rpc(self.base, {"jsonrpc": "2.0", "method": "notifications/initialized"}), (202, None))
        c, r = rpc(self.base, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {t["name"] for t in r["result"]["tools"]}
        self.assertEqual(
            names, {"omnifleet_create_task", "omnifleet_get_task", "omnifleet_list_tasks", "omnifleet_comment", "omnifleet_build", "omnifleet_status"}
        )
        self.assertEqual(rpc(self.base, {"jsonrpc": "2.0", "id": 3, "method": "ping"})[1]["result"], {})

    def test_unknown_protocol_version_gets_the_latest(self):
        r = rpc(self.base, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}})[1]
        self.assertEqual(r["result"]["protocolVersion"], "2025-06-18")

    def test_drive_a_task_end_to_end(self):
        r = call(self.base, "omnifleet_create_task", {"title": "Add a badge", "repo": "team/web", "description": "add it", "acceptance": "badge shows"})
        self.assertFalse(r["isError"], r)
        key = r["structuredContent"]["key"]
        self.assertTrue(r["structuredContent"]["queued"])
        self.assertEqual(json.loads(r["content"][0]["text"])["key"], key)
        t = call(self.base, "omnifleet_get_task", {"key": key})["structuredContent"]
        self.assertEqual((t["repo"], t["runs"][0]["status"]), ("team/web", "queued"))
        self.assertNotIn("agent_token_hash", t["runs"][0])
        self.assertTrue(call(self.base, "omnifleet_comment", {"key": key, "body": "use the blue badge"})["structuredContent"]["ok"])
        self.assertIn("use the blue badge", [c["body"] for c in call(self.base, "omnifleet_get_task", {"key": key})["structuredContent"]["comments"]])
        listed = call(self.base, "omnifleet_list_tasks", {"limit": 5})["structuredContent"]["tasks"]
        self.assertIn(key, [x["key"] for x in listed])
        self.assertIn("omnigent", call(self.base, "omnifleet_status")["structuredContent"])

    def test_tool_failures_are_results_not_protocol_errors(self):
        r = call(self.base, "omnifleet_create_task", {"title": "x", "repo": "elsewhere/app", "description": "d"})
        self.assertTrue(r["isError"])
        self.assertIn("not allowed", r["content"][0]["text"])
        self.assertTrue(call(self.base, "omnifleet_get_task", {"key": "NOPE-1"})["isError"])
        self.assertTrue(call(self.base, "omnifleet_comment", {"key": "NOPE-1", "body": "x"})["isError"])

    def test_protocol_errors(self):
        self.assertEqual(rpc(self.base, {"jsonrpc": "2.0", "id": 1, "method": "nope"})[1]["error"]["code"], -32601)
        self.assertEqual(rpc(self.base, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "rm_rf"}})[1]["error"]["code"], -32602)
        self.assertEqual(rpc(self.base, {"id": 1})[1]["error"]["code"], -32600)
        c, out = rpc(self.base, [{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/initialized"}])
        self.assertEqual((c, len(out), out[0]["id"]), (200, 1, 1))

    def test_needs_the_root_token_and_post(self):
        self.assertEqual(rpc(self.base, {"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=None)[0], 401)
        self.assertEqual(rpc(self.base, {"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="wrong")[0], 401)
        self.assertEqual(rpc(self.base, None, method="GET")[0], 405)


if __name__ == "__main__":
    unittest.main()

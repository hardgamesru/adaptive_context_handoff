"""Supplementary transport tests with a local toy peer, never a model substitute."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from codex_client import AppServer, RpcError

PEER = '''import json, sys, time
for line in sys.stdin:
    m = json.loads(line)
    method = m.get("method")
    if method == "timeout":
        continue
    if method == "disconnect":
        break
    if method == "broken":
        print("not-json", flush=True)
        continue
    if method == "error":
        print(json.dumps({"id":m["id"],"error":{"code":-32600,"message":"test"}}), flush=True)
        continue
    if method == "events":
        print(json.dumps({"method":"tick","params":{"sequence":1}}), flush=True)
        print(json.dumps({"id":"server-1","method":"unsafeApproval","params":{}}), flush=True)
    if "id" in m and "method" in m:
        print(json.dumps({"id":m["id"],"result":{"ok":True}}), flush=True)
'''


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        Path(self.temp.name, "app-server").write_text(PEER, encoding="utf-8")
        self.sent = []
        self.server = AppServer(sys.executable, cwd=self.temp.name, env=os.environ.copy(),
                                log=lambda direction, msg: self.sent.append((direction, msg)))

    def tearDown(self):
        self.server.close()
        self.temp.cleanup()

    def test_response_notifications_and_fail_closed_server_request(self):
        self.assertEqual(self.server.request("events"), {"ok": True})
        self.server.wait_event(lambda m: m.get("method") == "tick", timeout=1)
        self.server.wait_event(lambda m: m.get("id") == "server-1", timeout=1)
        self.assertTrue(any(m.get("method") == "unsafeApproval" for _, m in self.server.events))
        self.assertTrue(any(d == "send" and m.get("id") == "server-1"
                            and m.get("error", {}).get("code") == -32601 for d, m in self.sent))
        self.assertEqual(self.server.request("echo"), {"ok": True})

    def test_rpc_error(self):
        with self.assertRaises(RpcError) as error:
            self.server.request("error")
        self.assertEqual(error.exception.error["code"], -32600)

    def test_explicit_server_request_allowlist(self):
        self.server.server_request_methods = frozenset({"unsafeApproval"})
        self.assertEqual(self.server.request("events"), {"ok": True})
        self.server.wait_event(lambda m: m.get("id") == "server-1", timeout=1)
        self.assertFalse(any(d == "send" and m.get("id") == "server-1" for d, m in self.sent))
        self.server.respond("server-1", {"accepted": False})
        self.assertEqual(self.server.request("echo"), {"ok": True})
        self.assertTrue(any(d == "send" and m.get("result") == {"accepted": False} for d, m in self.sent))

    def test_timeouts_and_later_response(self):
        with self.assertRaises(TimeoutError):
            self.server.request("timeout", timeout=0.03)
        with self.assertRaises(TimeoutError):
            self.server.wait_event(lambda _: True, timeout=0.03)
        self.assertEqual(self.server.request("echo"), {"ok": True})

    def test_disconnect(self):
        with self.assertRaises(ConnectionError):
            self.server.request("disconnect", timeout=1)

    def test_malformed_json(self):
        with self.assertRaises(ConnectionError):
            self.server.request("broken", timeout=1)
        self.assertEqual(self.server.failure, "JSONDecodeError")


if __name__ == "__main__":
    unittest.main()

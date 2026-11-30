"""Small synchronous stdio client; reader threads keep notifications live during RPCs.

Codex uses newline-delimited JSON-RPC messages without a `jsonrpc` member.
No raw protocol or stderr is ever persisted by this module.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import time


class RpcError(RuntimeError):
    def __init__(self, error):
        self.error = error
        super().__init__(f"RPC error code {error.get('code')}")


def codex_command(executable: str, args: list[str]) -> list[str] | str:
    path = shutil.which(executable) or executable
    if os.name == "nt" and Path(path).suffix.lower() in {".cmd", ".bat"}:
        # cmd.exe needs an extra outer pair of quotes around a quoted executable.
        # Only trusted CLI arguments belong here; never interpolate model output.
        if any(any(c in a for c in '\r\n&|<>^%!"') for a in [path, *args]):
            raise ValueError("Unsafe cmd wrapper argument; use native codex.exe")
        line = f'"{path}" ' + subprocess.list2cmdline(args)
        return f'"{os.environ.get("COMSPEC", "cmd.exe")}" /d /s /c "{line}"'
    return [path, *args]


class AppServer:
    def __init__(self, executable, *, cwd, env, log, args=(), server_request_methods=()):
        self.log = log
        self.events = []
        self.cv = threading.Condition()
        self.pending = {}
        self.next_id = 0
        self.write_lock = threading.Lock()
        self.closed = False
        self.failure = None
        # Explicit allowlist only: callers must respond to these requests from
        # their event loop. All other server requests still fail closed.
        self.server_request_methods = frozenset(server_request_methods)
        self.proc = subprocess.Popen(
            codex_command(str(executable), ["app-server", *args]), cwd=cwd, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="strict", bufsize=1,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        self.readers = [threading.Thread(target=self._read, daemon=True),
                        threading.Thread(target=self._stderr, daemon=True)]
        for reader in self.readers:
            reader.start()

    def _send(self, message):
        with self.write_lock:
            self.proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()

    def _stderr(self):
        # Drain to prevent deadlock; paths, auth errors and diagnostics may contain PII.
        try:
            for _ in self.proc.stderr:
                self.log("stderr", {"lineSuppressed": True})
        except (ValueError, UnicodeError):
            pass

    def _read(self):
        try:
            for line in self.proc.stdout:
                msg = json.loads(line)
                if not isinstance(msg, dict):
                    raise ValueError("non-object protocol message")
                self.log("receive", msg)
                if "method" in msg:
                    if "id" in msg and msg["method"] not in self.server_request_methods:
                        # Fail closed: never approve commands, file writes or token refresh.
                        refusal = {"id": msg["id"], "error": {
                            "code": -32601, "message": "Server requests disabled by POC"}}
                        self.log("send", refusal)
                        self._send(refusal)
                    with self.cv:
                        self.events.append((time.monotonic(), msg))
                        self.cv.notify_all()
                elif "id" in msg:
                    with self.cv:
                        target = self.pending.get(msg["id"])
                    if target:
                        target.put(msg)
        except (ValueError, OSError) as exc:
            self.failure = type(exc).__name__
        finally:
            with self.cv:
                self.closed = True
                for target in self.pending.values():
                    target.put(None)
                self.cv.notify_all()

    def request(self, method, params=None, timeout=30):
        with self.cv:
            if self.closed:
                raise ConnectionError("App Server disconnected")
            self.next_id += 1
            rpc_id = self.next_id
            target = queue.Queue()
            self.pending[rpc_id] = target
        msg = {"id": rpc_id, "method": method, "params": params or {}}
        try:
            self.log("send", msg)
            self._send(msg)
            try:
                response = target.get(timeout=timeout)
            except queue.Empty:
                raise TimeoutError(f"RPC timeout: {method}") from None
            if response is None:
                raise ConnectionError("App Server stdout closed")
            if "error" in response:
                raise RpcError(response["error"])
            if "result" not in response:
                raise ValueError("Malformed RPC response")
            return response["result"]
        finally:
            with self.cv:
                self.pending.pop(rpc_id, None)

    def notify(self, method, params=None):
        msg = {"method": method, "params": params or {}}
        self.log("send", msg)
        self._send(msg)

    def respond(self, rpc_id, result):
        msg = {"id": rpc_id, "result": result}
        self.log("send", msg)
        self._send(msg)

    def wait_event(self, predicate, *, after=0, timeout=60):
        deadline = time.monotonic() + timeout
        with self.cv:
            while True:
                for index in range(after, len(self.events)):
                    stamp, msg = self.events[index]
                    if predicate(msg):
                        return index, stamp, msg
                if self.closed:
                    raise ConnectionError("App Server disconnected while waiting for event")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Notification timeout")
                self.cv.wait(remaining)

    def close(self):
        # EOF is the normal stdio shutdown. Never wait indefinitely on a child.
        if self.proc.poll() is None:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=5)
        for reader in self.readers:
            reader.join(timeout=2)
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            if stream and not stream.closed:
                stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

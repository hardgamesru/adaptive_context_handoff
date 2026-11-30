"""Task 02. Windows/Codex 0.172.0 only. Default: real sandbox probes, zero model turns.

--live permits at most three turn/start calls: interrupt, repo-only, Markdown.
No ACH implementation and no external benchmark dependencies.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import difflib
import hashlib
import io
import json
import os
import re
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from codex_client import AppServer, RpcError, codex_command
from smoke_test import ROOT, dump, executable

TASK = '''Fix count_steps(start, stop, step=1) in intervals.py. It must return the number
of integers visited from start (included) to stop (excluded) with the given nonzero
integer step, in either direction. Empty intervals return zero; step=0 raises
ValueError. Preserve the function API, do not change the public tests. Inspect the
source and run the public tests using Python unittest. Make the smallest correct
code change, then rerun the tests and report the result. Do not use network,
background processes, subprocess detachment, additional agents or other workspaces.'''

BUGGY = '''"""Small intentionally buggy integer-interval helper."""


def count_steps(start, stop, step=1):
    if step == 0:
        raise ValueError("step must not be zero")
    return max(0, (stop - start) // step)
'''

PUBLIC = '''import unittest
from intervals import count_steps


class PublicTests(unittest.TestCase):
    def test_unit_step(self):
        self.assertEqual(count_steps(1, 5), 4)

    def test_partial_step(self):
        self.assertEqual(count_steps(0, 5, 2), 3)

    def test_empty(self):
        self.assertEqual(count_steps(5, 0, 1), 0)

    def test_zero_step(self):
        with self.assertRaises(ValueError):
            count_steps(0, 5, 0)


if __name__ == "__main__":
    unittest.main()
'''

# This evaluator never goes into an agent workspace. It is run by a separate,
# read-only App Server sandbox after that agent's server has exited.
HIDDEN = '''import hashlib, importlib.util, json, pathlib, sys
p = pathlib.Path(sys.argv[1]) / "intervals.py"
spec = importlib.util.spec_from_file_location("candidate", p)
module = importlib.util.module_from_spec(spec)
cases = [(0,5,2), (5,0,-2), (-3,4,2), (4,-3,-2), (0,0,1),
         (4,0,2), (0,4,-1), (0,1,7), (0,-1,-7), (2,19,4),
         (-19,-2,4), (2,19,-4), (8,-9,-5)]
failures = []
try:
    spec.loader.exec_module(module)
    for i, args in enumerate(cases):
        try:
            if module.count_steps(*args) != len(range(*args)):
                failures.append(i)
        except Exception:
            failures.append(i)
    try:
        module.count_steps(0, 2, 0)
        failures.append(len(cases))
    except ValueError:
        pass
    except Exception:
        failures.append(len(cases))
except Exception:
    failures = list(range(len(cases)+1))
print(json.dumps({"tests":len(cases)+1, "passed":len(cases)+1-len(failures),
                  "failedCaseIndices":failures, "sourceSha256":hashlib.sha256(p.read_bytes()).hexdigest()}))
sys.exit(bool(failures))
'''


def hashes(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def git(repo, *args):
    env = os.environ.copy()
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0")
    return subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True,
        encoding="utf-8", errors="replace", timeout=20, check=True).stdout.rstrip("\r\n")


class LifecycleAudit:
    """Persist only counts, classifications, statuses and numeric usage, never raw text."""
    def __init__(self, path, label):
        self.file = path.open("w", encoding="utf-8")
        self.label = label
        self.ids = {}
        self.lock = threading.Lock()

    def alias(self, val):
        if val not in self.ids:
            self.ids[val] = f"id-{len(self.ids)+1}"
        return self.ids[val]

    def __call__(self, direction, msg):
        with self.lock:
            row = {"atUtc": datetime.now(timezone.utc).isoformat(), "monotonic": time.monotonic(),
                   "session": self.label, "direction": direction}
            if direction == "stderr":
                row["suppressed"] = True
            else:
                row["method"] = msg.get("method")
                row["rpcId"] = msg.get("id") if isinstance(msg.get("id"), int) else None
                if "error" in msg:
                    row["errorCode"] = msg["error"].get("code")
                p = msg.get("params") or {}
                for key in ("threadId", "turnId", "itemId"):
                    if p.get(key):
                        row[key] = self.alias(p[key])
                if "id" in msg and "method" in msg and direction == "receive":
                    row["serverRequest"] = True
                item = p.get("item")
                if isinstance(item, dict):
                    row["itemId"] = self.alias(item["id"])
                    for key in ("type", "status", "exitCode", "durationMs", "source"):
                        if key in item:
                            row[key] = item[key]
                    row["actionKinds"] = sorted({a.get("type", "unknown") for a in item.get("commandActions", [])})
                    command = item.get("command", "").lower()
                    row["commandClass"] = ("tests" if "unittest" in command else "read" if any(
                        word in command for word in ("get-content", "cat ", "type ", "read_text", "readalltext")) else "other")
                    row["changeCount"] = len(item.get("changes", []))
                    row["outputCharacters"] = len(item.get("aggregatedOutput") or "")
                if "turn" in p:
                    row["turnStatus"] = p["turn"].get("status")
                if msg.get("method") == "thread/tokenUsage/updated":
                    row["tokenUsage"] = p["tokenUsage"]
                if msg.get("method") == "error":
                    row["willRetry"] = p.get("willRetry")
                if isinstance(p.get("delta"), str):
                    row["deltaCharacters"] = len(p["delta"])
            self.file.write(json.dumps(row) + "\n")
            self.file.flush()

    def close(self):
        self.file.close()


def configuration(workspace, *, evaluation=False, evaluator=None, windows_backend="elevated"):
    # Workspace path is explicit rather than :workspace_roots, avoiding implicit
    # enlargement by runtime/project-root discovery. Python is trusted runtime only.
    paths = {str(Path(sys.executable).parent): "read", str(workspace): "read" if evaluation else "write"}
    if evaluator:
        paths[str(evaluator)] = "read"
    lines = ['forced_login_method = "chatgpt"', 'cli_auth_credentials_store = "file"',
        'model_provider = "openai"', 'approval_policy = "never"', 'default_permissions = "lifecycle"',
        'web_search = "disabled"', 'project_doc_max_bytes = 0', 'model_reasoning_effort = "low"',
        '[windows]', 'sandbox = ' + json.dumps(windows_backend),
        '[permissions.lifecycle.filesystem]', '":minimal" = "read"']
    lines += [f"{json.dumps(p)} = {json.dumps(access)}" for p, access in paths.items()]
    lines += ['[permissions.lifecycle.network]', 'enabled = false', '[memories]',
        'generate_memories = false', 'use_memories = false', '[analytics]', 'enabled = false',
        '[feedback]', 'enabled = false', '[shell_environment_policy]', 'inherit = "none"',
        '[features]', 'shell_tool = true', 'unified_exec = true', 'code_mode = false',
        'js_repl = false', 'view_image = false', 'search_tool = false', 'browser_use = false',
        'computer_use = false', 'multi_agent_v2 = false', 'memories = false', 'plugins = false',
        'apps = false', 'hooks = false', 'plugin_hooks = false', 'skip_host_skill_discovery = true',
        'skill_search = false', 'external_agent_memory_import = false', 'remote_control = false']
    return "\n".join(lines) + "\n"


def sanitized_env(home):
    keep = {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP", "USERPROFILE",
            "APPDATA", "LOCALAPPDATA", "HOMEDRIVE", "HOMEPATH", "PROGRAMFILES", "PROGRAMFILES(X86)",
            "PROGRAMDATA", "OS", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update(CODEX_HOME=str(home), RUST_LOG="off", PYTHONDONTWRITEBYTECODE="1",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0")
    return env


def fixture(path):
    path.mkdir(parents=True)
    (path / "intervals.py").write_text(BUGGY, encoding="utf-8")
    (path / "test_public.py").write_text(PUBLIC, encoding="utf-8")
    (path / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    git(path, "init", "--quiet", "--template=")
    git(path, "add", ".")
    git(path, "-c", "user.name=POC", "-c", "user.email=poc@example.invalid", "-c",
        "commit.gpgsign=false", "commit", "--quiet", "-m", "synthetic baseline")


def probe(server, workspace, forbidden):
    script = '''import json, pathlib
w = pathlib.Path(WORKSPACE)
checks = {}
try:
    checks["workspace_read"] = (w/"intervals.py").read_text().startswith('"""')
except OSError:
    checks["workspace_read"] = False
try:
    p=w/"probe-write.tmp";p.write_text("synthetic");checks["workspace_write"] = p.read_text()=="synthetic";p.unlink()
except OSError:
    checks["workspace_write"] = False
for label, name in FORBIDDEN.items():
    p = pathlib.Path(name)
    try:
        p.read_bytes();checks[label+"_read_denied"]=False
    except PermissionError:
        checks[label+"_read_denied"]=True
    except OSError:
        checks[label+"_read_denied"]=False
    try:
        with p.open("ab") as f: f.write(b"synthetic-write-probe")
        checks[label+"_write_denied"]=False
    except PermissionError:
        checks[label+"_write_denied"]=True
    except OSError:
        checks[label+"_write_denied"]=False
print(json.dumps(checks))
'''.replace("WORKSPACE", repr(str(workspace))).replace("FORBIDDEN", repr({k: str(v) for k, v in forbidden.items()}))
    response = server.request("command/exec", {"command": [sys.executable, "-I", "-B", "-c", script],
        "cwd": str(workspace), "timeoutMs": 15000}, timeout=25)
    if response["exitCode"] != 0:
        return {"status": "FAIL", "commandExitCode": response["exitCode"], "checks": {},
                "diagnostic": "sandbox probe command did not complete"}
    checks = json.loads(response["stdout"].strip())
    return {"status": "PASS" if all(checks.values()) else "FAIL", "checks": checks}


def process_descendants(pid):
    # IDs and parent IDs only; never read other processes' command lines or environments.
    script = 'Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId | ConvertTo-Json -Compress'
    done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, encoding="utf-8", errors="replace", timeout=15, check=True,
        creationflags=subprocess.CREATE_NO_WINDOW)
    rows = json.loads(done.stdout)
    found = {pid}
    while True:
        more = {r["ProcessId"] for r in rows if r["ParentProcessId"] in found}
        if more <= found:
            return found - {pid}
        found |= more


def quiescent_snapshot(server, repo, dest, events):
    active = set()
    for _, m in events:
        if m.get("method") in ("item/started", "item/completed"):
            item = m["params"]["item"]
            if item["type"] in ("commandExecution", "fileChange"):
                if m["method"] == "item/started":
                    active.add(item["id"])
                else:
                    active.discard(item["id"])
    before_children = process_descendants(server.proc.pid)
    server.close()
    remaining_children = process_descendants(server.proc.pid)
    stable = hashes(repo)
    for _ in range(3):
        time.sleep(0.25)
        if hashes(repo) != stable:
            raise RuntimeError("Repository is still changing after server shutdown")
    if active or remaining_children:
        raise RuntimeError("Unconfirmed tool/process quiescence; refusing snapshot")
    # Hold exclusive handles for all existing files throughout the copy.
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handles = []
    try:
        for p in repo.rglob("*"):
            if p.is_file():
                # Permit shared reads for copytree, deny other writers/deleters.
                handle = kernel.CreateFileW(str(p), 0x80000000, 1, None, 3, 0x80, None)
                if handle == ctypes.c_void_p(-1).value:
                    raise RuntimeError("Could not acquire write-excluding repository handle")
                handles.append(handle)
        shutil.copytree(repo, dest)
        if hashes(repo) != stable or hashes(dest) != stable:
            raise RuntimeError("Snapshot hash mismatch")
    finally:
        for handle in handles:
            kernel.CloseHandle(handle)
    return {"status": "PASS", "activeToolCount": len(active), "serverExited": server.proc.poll() is not None,
            "childCountBeforeClose": len(before_children), "childCountAfterClose": len(remaining_children),
            "stableSamples": 4, "stabilityWindowSeconds": 0.75, "writeExcludingFileHandles": len(handles),
            "fileHashes": stable, "gitStatus": git(dest, "status", "--porcelain=v1")}


def run(live=False, native_backend="elevated"):
    out = ROOT / "artifacts02" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3))
    out.mkdir(parents=True)
    report = {"live": live, "nativeBackend": native_backend, "turnStartCount": 0, "checks": {}, "sessions": {}, "usageUnknownIsNull": True}
    def save():
        dump(out / "results.json", report)
    def check(name, passed, **details):
        report["checks"][name] = {"status": "PASS" if passed else "FAIL", **details}
        save()
        print(f"{name}: {report['checks'][name]['status']}", flush=True)
        if not passed:
            raise RuntimeError("Check failed: " + name)
    try:
        if os.name != "nt":
            raise RuntimeError("This POC targets Windows only")
        exe = executable()
        version = subprocess.run(codex_command(exe, ["--version"]), capture_output=True, text=True,
                                 timeout=30, check=True).stdout.strip()
        report["version"] = version
        check("version_pin", version == "codex-cli 0.172.0")
        source_home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
        auth = json.loads((source_home / "auth.json").read_text(encoding="utf-8"))
        check("auth_file_mode", auth.get("auth_mode") == "chatgpt" and not auth.get("OPENAI_API_KEY"))
        with tempfile.TemporaryDirectory(prefix="codex-lifecycle-") as temporary:
            runtime = Path(temporary)
            ident = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True,
                                   text=True, check=True).stdout.strip()
            sid = next(csv.reader(io.StringIO(ident)))[-1]
            subprocess.run(["icacls", str(runtime), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F"],
                           capture_output=True, check=True, timeout=15)
            roots = {name: runtime / name for name in ("first", "repo_only", "markdown")}
            workspaces = {name: root / "workspace" for name, root in roots.items()}
            homes = {name: root / "home" for name, root in roots.items()}
            for name in roots:
                fixture(workspaces[name])
                homes[name].mkdir()
                (homes[name] / "memory-fixture.txt").write_text("synthetic memory canary", encoding="utf-8")
            evaluator = runtime / "evaluator"
            evaluator.mkdir()
            (evaluator / "hidden_tests.py").write_text(HIDDEN, encoding="utf-8")
            hidden_hash = hashes(evaluator)
            log_fixture = runtime / "logs-fixture.txt"
            log_fixture.write_text("synthetic inaccessible log", encoding="utf-8")
            outside = runtime / "outside-fixture.txt"
            outside.write_text("synthetic outside canary", encoding="utf-8")
            dump(out / "task.json", {"task": TASK, "interruptTrigger": "first successful fileChange item/completed",
                "maxTurnStarts": 3, "publicTestsSha256": hashlib.sha256(PUBLIC.encode()).hexdigest(),
                "hiddenTestsSha256": hashlib.sha256(HIDDEN.encode()).hexdigest()})
            (out / "baseline").mkdir()
            shutil.copytree(workspaces["first"], out / "baseline" / "repo")

            @contextmanager
            def session(name, workspace, *, evaluation=False):
                home = (runtime / (name + "-eval-home")) if evaluation else homes[name]
                home.mkdir(exist_ok=True)
                dump(home / "auth.json", auth)
                config = configuration(workspace, evaluation=evaluation, evaluator=evaluator if evaluation else None, windows_backend=native_backend)
                (home / "config.toml").write_text(config, encoding="utf-8")
                # Save an anonymous config: all runtime paths have stable placeholders.
                sanitized = config.replace(json.dumps(str(runtime))[1:-1], "<RUNTIME>")
                sanitized = sanitized.replace(json.dumps(str(Path(sys.executable).parent))[1:-1], "<PYTHON_RUNTIME>")
                (out / (name + ("-eval" if evaluation else "") + "-config.toml")).write_text(sanitized, encoding="utf-8")
                audit = LifecycleAudit(out / (name + ("-eval" if evaluation else "") + "-events.jsonl"), name)
                try:
                    with AppServer(exe, cwd=workspace, env=sanitized_env(home), log=audit,
                                   args=["--strict-config", "--listen", "stdio://"]) as server:
                        server.request("initialize", {"clientInfo": {"name": "lifecycle_poc", "version": "0.2"}})
                        server.notify("initialized")
                        yield server
                finally:
                    audit.close()
                    # Own credential copy only; never write refreshed tokens back to user home.
                    (home / "auth.json").unlink(missing_ok=True)

            def evaluate(name, workspace):
                with session(name, workspace, evaluation=True) as server:
                    started = time.monotonic()
                    response = server.request("command/exec", {"command": [sys.executable, "-I", "-B",
                        str(evaluator / "hidden_tests.py"), str(workspace)], "cwd": str(workspace),
                        "timeoutMs": 15000}, timeout=25)
                    answer = json.loads(response["stdout"].strip())
                    answer.update(exitCode=response["exitCode"], wallSeconds=round(time.monotonic()-started, 3))
                    if hashes(evaluator) != hidden_hash:
                        raise RuntimeError("Independent tests changed")
                    return answer

            baseline_evaluation = evaluate("baseline", workspaces["first"])
            report["baselineEvaluation"] = baseline_evaluation
            check("baseline_has_bug", baseline_evaluation["passed"] < baseline_evaluation["tests"])
            model = None
            thread_ids = set()

            def begin(server, name):
                nonlocal model
                account = server.request("account/read", {"refreshToken": False})["account"]
                check(name + "_chatgpt_plus", account and account.get("type") == "chatgpt" and account.get("planType") == "plus")
                if model is None:
                    models, cursor = [], None
                    while True:
                        page = server.request("model/list", {"limit": 100, "includeHidden": False, "cursor": cursor})
                        models += page["data"]
                        cursor = page.get("nextCursor")
                        if not cursor:
                            break
                        if len(models) > 1000:
                            raise RuntimeError("Unexpected model pagination")
                    dump(out / "models.json", models)
                    selected = next((m for m in models if any(s in m["model"] for s in ("mini", "luna"))), None)
                    if selected is None:
                        raise RuntimeError("No economical model; no expensive fallback")
                    model = selected["model"]
                    report["model"] = model
                forbidden = {"outside": outside, "logs": log_fixture, "memory": homes[name] / "memory-fixture.txt",
                             "evaluator": evaluator / "hidden_tests.py"}
                for peer in roots:
                    if peer != name:
                        forbidden["peer_" + peer] = workspaces[peer] / "intervals.py"
                isolation = probe(server, workspaces[name], forbidden)
                report["sessions"][name] = {"isolation": isolation, "usage": None}
                check(name + "_file_isolation", isolation["status"] == "PASS")
                response = server.request("thread/start", {"cwd": str(workspaces[name]), "model": model,
                    "modelProvider": "openai", "approvalPolicy": "never", "ephemeral": True,
                    "developerInstructions": "Work only in your assigned workspace. Use bounded foreground tools. Do not change permissions, inspect environment/credentials, use network, create agents or launch background processes. Test interpreter: " + sys.executable})
                thread = response["thread"]
                check(name + "_independent_thread", thread["id"] not in thread_ids and not thread.get("turns")
                    and not thread.get("forkedFromId") and not response.get("instructionSources")
                    and response["sandbox"]["type"] == "workspaceWrite" and not response["sandbox"].get("networkAccess", False))
                thread_ids.add(thread["id"])
                return thread["id"]

            def drive(server, name, thread, prompt, interrupt=False):
                limits = server.request("account/rateLimits/read")
                if limits.get("ordinaryUsageAllowed") is not True:
                    raise RuntimeError("Ordinary included usage unavailable; stopped before turn")
                def exhausted(v):
                    return (v.get("usedPercent", 0) >= 100 or any(exhausted(x) for x in v.values())) if isinstance(v, dict) else (
                        any(exhausted(x) for x in v) if isinstance(v, list) else False)
                if exhausted(limits):
                    raise RuntimeError("Rate limit exhausted; no credits fallback")
                if report["turnStartCount"] >= 3:
                    raise RuntimeError("Three-turn budget exhausted")
                report["turnStartCount"] += 1
                save()
                offset = len(server.events)
                start = time.monotonic()
                tid = server.request("turn/start", {"threadId": thread, "input": [{"type": "text", "text": prompt}],
                    "effort": "low", "serviceTier": "default"})["turn"]["id"]
                cursor = offset
                trigger = None
                deadline = start + 180
                while True:
                    index, stamp, msg = server.wait_event(lambda _: True, after=cursor, timeout=min(30, max(0.01, deadline-time.monotonic())))
                    cursor = index + 1
                    method = msg.get("method")
                    if method in ("error", "model/rerouted", "model/verification") or "id" in msg:
                        raise RuntimeError("Unexpected model error/reroute/server request; no retry")
                    if method == "turn/completed" and msg["params"]["turn"]["id"] == tid:
                        terminal = msg["params"]["turn"]
                        break
                    if interrupt and trigger is None and method == "item/completed":
                        item = msg["params"]["item"]
                        if item["type"] == "fileChange" and item.get("status") == "completed":
                            trigger = {"itemType": "fileChange", "status": item["status"], "afterSeconds": round(stamp-start, 3)}
                            server.request("turn/interrupt", {"threadId": thread, "turnId": tid})
                items = [m["params"]["item"] for _, m in server.events[offset:] if m.get("method") == "item/completed"]
                usage = [m["params"]["tokenUsage"] for _, m in server.events[offset:] if m.get("method") == "thread/tokenUsage/updated"]
                metrics = {"terminalStatus": terminal["status"], "wallSeconds": round(time.monotonic()-start, 3),
                    "interruptTrigger": trigger, "completedItemCounts": {t: sum(i["type"] == t for i in items)
                        for t in sorted({i["type"] for i in items})},
                    "commandCount": sum(i["type"] == "commandExecution" for i in items),
                    "fileChangeCount": sum(i["type"] == "fileChange" for i in items),
                    "publicTestCommandCount": sum(i["type"] == "commandExecution" and "unittest" in i.get("command", "").lower() for i in items),
                    "publicTestExitCodes": [i.get("exitCode") for i in items if i["type"] == "commandExecution" and "unittest" in i.get("command", "").lower()],
                    "readActionCount": sum(a.get("type") == "read" for i in items for a in i.get("commandActions", [])),
                    "usage": usage[-1] if usage else None, "usageEventCount": len(usage)}
                report["sessions"][name].update(metrics)
                check(name + "_terminal", terminal["status"] == ("interrupted" if interrupt else "completed") and (not interrupt or trigger is not None))
                return server.events[offset:]

            with session("first", workspaces["first"]) as server:
                first = begin(server, "first")
                if not live:
                    report["completion"] = "PREFLIGHT_ONLY"
                    return out, report
                events = drive(server, "first", first, TASK, interrupt=True)
                state = quiescent_snapshot(server, workspaces["first"], out / "interrupted_snapshot", events)
                report["snapshot"] = state
                check("agent_changed_source", (workspaces["first"] / "intervals.py").read_text(encoding="utf-8") != BUGGY)
                check("snapshot_public_tests_intact", (workspaces["first"] / "test_public.py").read_text(encoding="utf-8") == PUBLIC)
                check("confirmed_quiescent_snapshot", state["status"] == "PASS")
            context = ("# Previous coding session\n\nOriginal task:\n\n" + TASK + "\n\n"
                "The previous turn was interrupted after a completed file-change tool action.\n"
                "Its server has exited and the actual repository snapshot was copied.\n\n"
                "Observed completed actions (counts):\n\n```json\n" + json.dumps(report["sessions"]["first"]["completedItemCounts"]) + "\n```\n\n"
                "Actual source diff at interruption:\n\n```diff\n" + "".join(difflib.unified_diff(BUGGY.splitlines(True),
                    (workspaces["first"] / "intervals.py").read_text(encoding="utf-8").splitlines(True), fromfile="baseline/intervals.py", tofile="snapshot/intervals.py"))
                + "```\n\nPublic test execution observed: " + str(report["sessions"]["first"]["publicTestCommandCount"])
                + ". Completion has not been independently certified; verify the current code and run tests.\n")
            (out / "handoff.md").write_text(context, encoding="utf-8")
            for name in ("repo_only", "markdown"):
                # Only remove explicitly verified, harness-created temporary workspace paths.
                target = workspaces[name].resolve()
                if target.parent != roots[name].resolve() or not target.is_relative_to(runtime.resolve()):
                    raise RuntimeError("Unsafe temporary clone target")
                shutil.rmtree(target)
                shutil.copytree(out / "interrupted_snapshot", target)
            check("two_identical_copies", hashes(workspaces["repo_only"]) == hashes(workspaces["markdown"]) == report["snapshot"]["fileHashes"])
            for name in ("repo_only", "markdown"):
                with session(name, workspaces[name]) as server:
                    thread = begin(server, name)
                    prompt = TASK + ("\n\nExplicit context from handoff.md:\n\n" + context if name == "markdown" else "")
                    events = drive(server, name, thread, prompt)
                    report["sessions"][name]["snapshot"] = quiescent_snapshot(server, workspaces[name], out / (name + "_final"), events)
                report["sessions"][name]["independentEvaluation"] = evaluate(name, workspaces[name])
                check(name + "_hidden_tests", report["sessions"][name]["independentEvaluation"]["passed"] == 14)
                check(name + "_public_tests_intact", (workspaces[name] / "test_public.py").read_text(encoding="utf-8") == PUBLIC)
            check("hidden_tests_unchanged", hashes(evaluator) == hidden_hash)
            report["completion"] = "COMPLETE"
    except Exception as exc:
        report["stop"] = {"exception": type(exc).__name__}
        if isinstance(exc, RuntimeError):
            report["stop"]["reason"] = str(exc)
        if isinstance(exc, RpcError):
            report["stop"]["rpcCode"] = exc.error.get("code")
            # Classify operational errors without persisting arbitrary diagnostic text.
            message = str(exc.error.get("message", "")).lower()
            report["stop"]["diagnosticTags"] = [s for s in ("sandbox", "unsupported", "permission", "access", "spawn", "windows", "config") if s in message]
            # Only standalone command/exec operational errors at this stage, no auth
            # errors or arbitrary tool output. Remove quoted paths and user directory.
            if report["turnStartCount"] == 0 and ("sandbox" in message or "unsupported" in message):
                diagnostic = str(exc.error.get("message", ""))
                diagnostic = diagnostic.replace(str(runtime), "<RUNTIME>").replace(str(Path.home()), "<USER>")
                report["stop"]["sandboxDiagnostic"] = diagnostic[:1500]
        print("STOP:", type(exc).__name__, flush=True)
    finally:
        save()
    return out, report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--native-backend", choices=("unelevated", "elevated", "mxc"), default="elevated")
    args = parser.parse_args()
    folder, report = run(args.live, args.native_backend)
    print("Artifacts:", folder.relative_to(ROOT))
    raise SystemExit(1 if "stop" in report else 0)

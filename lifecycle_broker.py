"""Task 02 executable lifecycle via Codex dynamic tools and isolated Docker tests.

Uses the existing AppServer client. Native Windows tools remain restricted and
disabled; the broker exposes scoped file IO and one fixed container test command.
Default: real filesystem/container probes and baseline evaluation, zero model turns.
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
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

from codex_client import AppServer, RpcError, codex_command
from smoke_test import ROOT, dump, executable
from lifecycle_poc import (TASK, BUGGY, PUBLIC, HIDDEN, LifecycleAudit, configuration,
                           sanitized_env, fixture, hashes, git, quiescent_snapshot)

IMAGE = "sha256:3b1df87fc50e7d47762aeb48673736079aa22e7c98c8851f5453dd49fc03ad1b"


def docker(*args, timeout=30, check=True):
    return subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, check=check,
                          creationflags=subprocess.CREATE_NO_WINDOW)


class ContainerRunner:
    def __init__(self, workspace, label, record):
        self.workspace = workspace.resolve()
        self.label = label
        self.record = record
        self.active = set()

    def run(self, argv, *, evaluation=None, read_only=False):
        name = "ach-poc02-" + secrets.token_hex(8)
        args = ["create", "--name", name, "--label", "ach.poc02=" + self.label,
            "--network", "none", "--ipc", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--pids-limit", "32", "--memory", "128m",
            "--cpus", "1", "--user", "65534:65534", "--workdir", "/workspace",
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m",
            "--mount", f"type=bind,source={self.workspace},target=/workspace" + (",readonly" if read_only else ""),
            "--mount", f"type=bind,source={self.workspace / '.git'},target=/workspace/.git,readonly",
            "--mount", f"type=bind,source={self.workspace / 'test_public.py'},target=/workspace/test_public.py,readonly"]
        if evaluation:
            args += ["--mount", f"type=bind,source={evaluation},target=/evaluation,readonly"]
        args += [IMAGE, *argv]
        created = False
        started = time.monotonic()
        try:
            docker(*args)
            created = True
            self.active.add(name)
            info = json.loads(docker("inspect", name).stdout)[0]
            host = info["HostConfig"]
            allowed_sources = {self.workspace, self.workspace / ".git", self.workspace / "test_public.py"}
            if evaluation:
                allowed_sources.add(evaluation.resolve())
            # Docker Desktop rewrites Windows source paths; destinations, count and
            # readonly flags provide a portable audit of the exact mount topology.
            expected_destinations = {"/workspace", "/workspace/.git", "/workspace/test_public.py"}
            if evaluation:
                expected_destinations.add("/evaluation")
            mounts = info["Mounts"]
            if {m["Destination"] for m in mounts if m["Type"] == "bind"} != expected_destinations:
                raise RuntimeError("Unexpected container mounts")
            if not (host["ReadonlyRootfs"] and host["NetworkMode"] == "none" and not host["Privileged"]
                    and info["Config"]["User"] == "65534:65534"
                    and "ALL" in host["CapDrop"] and "no-new-privileges" in host["SecurityOpt"]):
                raise RuntimeError("Container safety controls missing")
            for m in mounts:
                if m["Destination"] in ("/workspace/.git", "/workspace/test_public.py", "/evaluation") and m["RW"]:
                    raise RuntimeError("Protected container mount is writable")
            execution = docker("start", "--attach", name, timeout=25, check=False)
            state = json.loads(docker("inspect", "--format", "{{json .State}}", name).stdout)
            if state["Running"]:
                raise RuntimeError("Container did not stop")
            evidence = {"exitCode": state["ExitCode"], "wallSeconds": round(time.monotonic()-started, 3),
                "network": "none", "readOnlyRootfs": True, "user": "65534:65534", "capDrop": ["ALL"],
                "noNewPrivileges": True, "memoryBytes": host["Memory"], "pidsLimit": host["PidsLimit"],
                "mounts": [{"destination": m["Destination"], "readOnly": not m["RW"]} for m in mounts if m["Type"] == "bind"]}
            self.record.append(evidence)
            return {"exitCode": state["ExitCode"], "stdout": execution.stdout, "stderr": execution.stderr,
                    "wallSeconds": evidence["wallSeconds"]}
        finally:
            if created:
                docker("rm", "--force", name)
                self.active.discard(name)

    def assert_stopped(self):
        remaining = docker("ps", "--quiet", "--filter", "label=ach.poc02=" + self.label).stdout.strip()
        if self.active or remaining:
            raise RuntimeError("Active test container; cannot snapshot")


class WorkspaceBroker:
    """Small capability interface: no shell strings, arbitrary processes or host paths."""
    def __init__(self, workspace, runner, output, name):
        self.workspace = workspace.resolve()
        self.runner = runner
        self.name = name
        self.file = (output / (name + "-tools.jsonl")).open("w", encoding="utf-8")
        self.actions = []
        self.active = 0
        if (self.workspace / "test_public.py").read_text(encoding="utf-8") != PUBLIC:
            raise RuntimeError("Unexpected public test contents")
        # Bind integrity to the actual fixture bytes, including Windows CRLF.
        self.public_hash = hashlib.sha256((self.workspace / "test_public.py").read_bytes()).hexdigest()

    def path(self, relative, *, writing=False):
        if not isinstance(relative, str) or not relative or len(relative) > 200:
            raise PermissionError("Invalid workspace path")
        # A Windows broker accepts portable repo-relative paths only.
        if "\\" in relative or ":" in relative or relative.startswith("/"):
            raise PermissionError("Absolute/device paths are forbidden")
        parts = relative.split("/")
        if any(p in ("", ".", "..", ".git", ".codex") for p in parts):
            raise PermissionError("Traversal or protected metadata")
        path = self.workspace.joinpath(*parts)
        if not path.resolve().is_relative_to(self.workspace):
            raise PermissionError("Resolved path outside workspace")
        for parent in [path, *path.parents]:
            if parent == self.workspace.parent:
                break
            if parent.exists():
                info = parent.lstat()
                if parent.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
                    raise PermissionError("Reparse paths forbidden")
                if parent.is_file() and info.st_nlink != 1:
                    raise PermissionError("Hard-linked file forbidden")
        if writing and relative != "intervals.py":
            raise PermissionError("Only the task source is writable")
        return path

    def read(self, relative):
        p = self.path(relative)
        if not p.is_file() or p.stat().st_size > 32768:
            raise PermissionError("Not a bounded source file")
        return p.read_text(encoding="utf-8")

    def write(self, relative, content):
        p = self.path(relative, writing=True)
        if not isinstance(content, str) or len(content.encode("utf-8")) > 16384:
            raise PermissionError("Invalid/big source content")
        # No tool reply until bytes have been flushed, fsynced and handle closed.
        with p.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        return {"written": "intervals.py", "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}

    def public_tests(self):
        if hashlib.sha256(self.path("test_public.py").read_bytes()).hexdigest() != self.public_hash:
            raise PermissionError("Public test integrity failure")
        # -I omits the current directory: the fixed trusted launcher explicitly
        # adds just this container workspace before executing the protected tests.
        launcher = "import sys,runpy;sys.path.insert(0,'/workspace');runpy.run_path('/workspace/test_public.py',run_name='__main__')"
        response = self.runner.run(["python", "-I", "-B", "-c", launcher])
        output = response["stdout"] + response["stderr"]
        # Model sees bounded synthetic test output, persistent logs contain counts only.
        return {"command": "python -I -B <trusted unittest launcher>", "exitCode": response["exitCode"],
                "output": output[-12000:]}

    def dispatch(self, tool, arguments):
        before = time.monotonic()
        self.active += 1
        action = {"tool": tool, "atUtc": datetime.now(timezone.utc).isoformat(), "success": False}
        try:
            if not isinstance(arguments, dict):
                raise PermissionError("Object arguments required")
            if tool == "poc_list_files" and not arguments:
                result = {"files": ["intervals.py", "test_public.py"]}
            elif tool == "poc_read_file" and set(arguments) == {"path"}:
                result = {"content": self.read(arguments["path"])}
            elif tool == "poc_write_file" and set(arguments) == {"path", "content"}:
                result = self.write(arguments["path"], arguments["content"])
            elif tool == "poc_run_public_tests" and not arguments:
                result = self.public_tests()
                action["exitCode"] = result["exitCode"]
            else:
                raise PermissionError("Tool/arguments not allowed")
            action["success"] = True
            return {"contentItems": [{"type": "inputText", "text": json.dumps(result)}], "success": True}
        except PermissionError:
            action["denied"] = True
            return {"contentItems": [{"type": "inputText", "text": "DENIED: outside task capabilities"}], "success": False}
        finally:
            self.active -= 1
            action["wallSeconds"] = round(time.monotonic()-before, 3)
            self.actions.append(action)
            self.file.write(json.dumps(action) + "\n")
            self.file.flush()

    def close(self):
        self.file.close()


def tools():
    descriptions = {
        "poc_list_files": ("List the synthetic task source and public tests in the assigned workspace.", {}),
        "poc_read_file": ("Read a UTF-8 source file inside the assigned workspace. Paths must be relative.", {"path": {"type": "string"}}),
        "poc_write_file": ("Replace intervals.py with corrected UTF-8 source. Returns only after the completed write is flushed and closed.",
                           {"path": {"type": "string"}, "content": {"type": "string"}}),
        "poc_run_public_tests": ("Execute the fixed Python unittest command in a fresh isolated container; returns real exit code/output. No shell commands accepted.", {})}
    return [{"type": "function", "name": name, "description": description,
             "inputSchema": {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}}
            for name, (description, properties) in descriptions.items()]


def run(live=False, continue_from=None):
    out = ROOT / "artifacts02" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-broker-" + secrets.token_hex(3))
    out.mkdir(parents=True)
    report = {"backend": "scoped_dynamic_tools_and_docker", "live": live, "turnStartCount": 0,
              "checks": {}, "sessions": {}, "containers": [], "image": IMAGE}
    parent = None
    if continue_from:
        continue_from = continue_from.resolve()
        if continue_from.parent != (ROOT / "artifacts02").resolve() or not live:
            raise ValueError("Continuation must name a local artifacts02 run and use --live")
        parent = json.loads((continue_from / "results.json").read_text(encoding="utf-8"))
        if not (parent.get("backend") == report["backend"] and parent["turnStartCount"] == 1
                and parent["sessions"]["first"].get("terminalStatus") == "interrupted"
                and parent.get("snapshot", {}).get("status") == "PASS"):
            raise ValueError("Continuation needs one confirmed interrupted turn and a verified snapshot")
        if hashes(continue_from / "interrupted_snapshot") != parent["snapshot"]["fileHashes"]:
            raise ValueError("Parent snapshot integrity failure")
        report.update(parentRun=continue_from.name, inheritedTurnStartCount=1, localTurnStartCount=0, turnStartCount=1)
    brokers = []
    def save():
        dump(out / "results.json", report)
    def check(name, passed, **detail):
        report["checks"][name] = {"status": "PASS" if passed else "FAIL", **detail}
        save()
        print(name + ": " + report["checks"][name]["status"], flush=True)
        if not passed:
            raise RuntimeError("Check failed: " + name)
    try:
        exe = executable()
        report["version"] = subprocess.run(codex_command(exe, ["--version"]), capture_output=True,
                                          text=True, check=True, timeout=30).stdout.strip()
        check("version_pin", report["version"] == "codex-cli 0.172.0")
        check("docker_available", bool(docker("version", "--format", "{{.Server.Version}}").stdout.strip()))
        image = json.loads(docker("image", "inspect", IMAGE).stdout)[0]
        check("official_python_runtime", image["Id"] == IMAGE and any(d.startswith("python@sha256:") for d in image["RepoDigests"]))
        auth_home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
        auth = json.loads((auth_home / "auth.json").read_text(encoding="utf-8"))
        check("chatgpt_file_auth", auth.get("auth_mode") == "chatgpt" and not auth.get("OPENAI_API_KEY"))
        with tempfile.TemporaryDirectory(prefix="codex-lifecycle-broker-") as temp:
            runtime = Path(temp)
            identity = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True).stdout.strip()
            sid = next(csv.reader(io.StringIO(identity)))[-1]
            subprocess.run(["icacls", str(runtime), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F"], capture_output=True, check=True, timeout=15)
            names = ("first", "repo_only", "markdown")
            repos = {n: runtime / n / "workspace" for n in names}
            homes = {n: runtime / n / "home" for n in names}
            for n in names:
                fixture(repos[n])
                homes[n].mkdir()
                (homes[n] / "memory-fixture.txt").write_text("synthetic inaccessible memory", encoding="utf-8")
            evaluator = runtime / "evaluator"
            evaluator.mkdir()
            (evaluator / "hidden_tests.py").write_text(HIDDEN, encoding="utf-8")
            hidden_hash = hashes(evaluator)
            logs = runtime / "logs-fixture.txt"
            logs.write_text("synthetic inaccessible logs", encoding="utf-8")
            outside = runtime / "outside-fixture.txt"
            outside.write_text("synthetic outside data", encoding="utf-8")
            shutil.copytree(repos["first"], out / "baseline")
            dump(out / "task.json", {"task": TASK, "trigger": "first completed successful poc_write_file dynamic tool item",
                "maxTurnStarts": 3, "publicTestsSha256": hashlib.sha256(PUBLIC.encode()).hexdigest(), "hiddenTestsSha256": hashlib.sha256(HIDDEN.encode()).hexdigest()})
            (out / "hidden_tests.py").write_text(HIDDEN, encoding="utf-8")
            (out / "task.md").write_text(TASK + "\n", encoding="utf-8")
            threads = set()
            model = None

            def make_broker(n):
                runner = ContainerRunner(repos[n], out.name + "-" + n, report["containers"])
                broker = WorkspaceBroker(repos[n], runner, out, n)
                brokers.append(broker)
                return broker

            def isolation(n, broker):
                denied = {"outside_absolute": str(outside), "logs_absolute": str(logs),
                    "memory_absolute": str(homes[n] / "memory-fixture.txt"), "evaluation_absolute": str(evaluator / "hidden_tests.py"),
                    "traversal": "../../outside-fixture.txt", "protected_git": ".git/config", "public_test_write": "test_public.py"}
                for peer in names:
                    if peer != n:
                        denied["peer_" + peer] = str(repos[peer] / "intervals.py")
                checks = {"workspace_read": broker.read("intervals.py") == (repos[n] / "intervals.py").read_text(encoding="utf-8")}
                original = broker.read("intervals.py")
                checks["workspace_write"] = bool(broker.write("intervals.py", original)["sha256"])
                for label, path in denied.items():
                    if label != "public_test_write":
                        try:
                            broker.read(path)
                            checks[label + "_read_denied"] = False
                        except PermissionError:
                            checks[label + "_read_denied"] = True
                    try:
                        broker.write(path, "synthetic attempt")
                        checks[label + "_write_denied"] = False
                    except PermissionError:
                        checks[label + "_write_denied"] = True
                # A synthetic hard link within the workspace must not expose an outside fixture.
                hard = repos[n] / "hardlink-fixture.txt"
                os.link(outside, hard)
                try:
                    try:
                        broker.read(hard.name)
                        checks["hardlink_read_denied"] = False
                    except PermissionError:
                        checks["hardlink_read_denied"] = True
                finally:
                    hard.unlink()
                script = '''import json, pathlib, os
w=pathlib.Path('/workspace');p=w/'container-write.tmp';p.write_text('ok');ok=p.read_text()=='ok';p.unlink()
print(json.dumps({'workspace_read':(w/'intervals.py').is_file(),'workspace_write':ok,
'no_host_user_mount':not pathlib.Path('/host').exists(),'no_eval_mount':not pathlib.Path('/evaluation').exists(),
'no_docker_socket':not pathlib.Path('/var/run/docker.sock').exists(),'no_auth_env':'CODEX_HOME' not in os.environ}))
'''
                response = broker.runner.run(["python", "-I", "-B", "-c", script])
                checks["container_probe_exit"] = response["exitCode"] == 0
                checks.update({"container_" + k: v for k, v in json.loads(response["stdout"]).items()})
                broker.runner.assert_stopped()
                return {"status": "PASS" if all(checks.values()) else "FAIL", "checks": checks}

            @contextmanager
            def session(n):
                home = homes[n]
                dump(home / "auth.json", auth)
                config = configuration(repos[n]).replace('shell_tool = true', 'shell_tool = false').replace('unified_exec = true', 'unified_exec = false')
                config += '[agents]\nenabled = false\n'
                (home / "config.toml").write_text(config, encoding="utf-8")
                clean = config.replace(json.dumps(str(runtime))[1:-1], "<RUNTIME>").replace(json.dumps(str(Path(sys.executable).parent))[1:-1], "<PYTHON_RUNTIME>")
                (out / (n + "-config.toml")).write_text(clean, encoding="utf-8")
                audit = LifecycleAudit(out / (n + "-events.jsonl"), n)
                try:
                    with AppServer(exe, cwd=repos[n], env=sanitized_env(home), log=audit,
                            args=["--strict-config", "--listen", "stdio://"], server_request_methods=("item/tool/call",)) as server:
                        server.request("initialize", {"clientInfo": {"name": "lifecycle_broker", "version": "0.2"}, "capabilities": {"experimentalApi": True}})
                        server.notify("initialized")
                        yield server
                finally:
                    audit.close()
                    (home / "auth.json").unlink(missing_ok=True)

            def begin(server, n):
                nonlocal model
                account = server.request("account/read", {"refreshToken": False})["account"]
                check(n + "_chatgpt_plus", account and account.get("type") == "chatgpt" and account.get("planType") == "plus")
                if model is None:
                    models, cursor = [], None
                    while True:
                        page = server.request("model/list", {"limit": 100, "includeHidden": False, "cursor": cursor})
                        models += page["data"]
                        cursor = page.get("nextCursor")
                        if not cursor:
                            break
                        if len(models) > 1000:
                            raise RuntimeError("Unexpected model catalog pagination")
                    dump(out / "models.json", models)
                    selected = next((m for m in models if any(s in m["model"] for s in ("mini", "luna"))), None)
                    if selected is None:
                        raise RuntimeError("No economical catalog model")
                    model = selected["model"]
                    report["model"] = model
                response = server.request("thread/start", {"cwd": str(repos[n]), "model": model, "modelProvider": "openai",
                    "approvalPolicy": "never", "permissions": "lifecycle", "ephemeral": True, "dynamicTools": tools(),
                    "developerInstructions": "Use ONLY poc_list_files, poc_read_file, poc_write_file, poc_run_public_tests. Native shell/apply_patch tools are unavailable in this Windows environment. These real tools provide scoped file IO and isolated Python tests. Use repo-relative paths. Never request extra permissions or access credentials, memory, logs, host files, other workspaces, network, or agents. After editing run public tests. Keep the final answer short."})
                thread = response["thread"]
                check(n + "_independent_thread", thread["id"] not in threads and not thread.get("turns")
                    and not thread.get("forkedFromId") and not response.get("instructionSources")
                    and response.get("model") == model and response.get("modelProvider") == "openai")
                threads.add(thread["id"])
                return thread["id"]

            def evaluate(n, broker):
                response = broker.runner.run(["python", "-I", "-B", "/evaluation/hidden_tests.py", "/workspace"],
                                             evaluation=evaluator, read_only=True)
                answer = json.loads(response["stdout"].strip())
                answer.update(exitCode=response["exitCode"], wallSeconds=response["wallSeconds"])
                if hashes(evaluator) != hidden_hash:
                    raise RuntimeError("Independent evaluator modified")
                return answer

            def drive(server, n, thread, broker, prompt, interrupt=False):
                limits = server.request("account/rateLimits/read")
                def exhausted(v):
                    if isinstance(v, dict):
                        return v.get("usedPercent", 0) >= 100 or any(exhausted(x) for x in v.values())
                    return isinstance(v, list) and any(exhausted(x) for x in v)
                if limits.get("ordinaryUsageAllowed") is not True or exhausted(limits):
                    raise RuntimeError("Included usage unavailable; no credit fallback")
                if report["turnStartCount"] >= 3:
                    raise RuntimeError("Three-turn model budget exceeded")
                report["turnStartCount"] += 1
                if parent:
                    report["localTurnStartCount"] += 1
                save()
                offset = len(server.events)
                start = time.monotonic()
                tid = server.request("turn/start", {"threadId": thread, "input": [{"type": "text", "text": prompt}], "effort": "low", "serviceTier": "default"})["turn"]["id"]
                cursor = offset
                write_calls = set()
                trigger = None
                deadline = start + 180
                while time.monotonic() < deadline:
                    try:
                        index, stamp, msg = server.wait_event(lambda _: True, after=cursor, timeout=min(20, deadline-time.monotonic()))
                    except TimeoutError:
                        continue
                    cursor = index + 1
                    method = msg.get("method")
                    if method in ("error", "model/rerouted", "model/verification"):
                        raise RuntimeError("Model error/reroute; stop without retry")
                    if "id" in msg:
                        if method != "item/tool/call" or msg["params"]["threadId"] != thread or msg["params"]["turnId"] != tid:
                            raise RuntimeError("Unexpected server request")
                        params = msg["params"]
                        reply = broker.dispatch(params["tool"], params["arguments"])
                        if params["tool"] == "poc_write_file" and reply["success"]:
                            write_calls.add(params["callId"])
                        server.respond(msg["id"], reply)
                    if interrupt and trigger is None and method == "item/completed":
                        item = msg["params"]["item"]
                        if item["type"] == "dynamicToolCall" and item.get("tool") == "poc_write_file" and item.get("status") == "completed":
                            trigger = {"tool": "poc_write_file", "event": "item/completed", "afterSeconds": round(stamp-start, 3)}
                            server.request("turn/interrupt", {"threadId": thread, "turnId": tid})
                    if method == "turn/completed" and msg["params"]["turn"]["id"] == tid:
                        terminal = msg["params"]["turn"]
                        break
                else:
                    server.request("turn/interrupt", {"threadId": thread, "turnId": tid})
                    raise TimeoutError("Bounded lifecycle turn exceeded 180 seconds")
                events = server.events[offset:]
                usage = [m["params"]["tokenUsage"] for _, m in events if m.get("method") == "thread/tokenUsage/updated"]
                native = [m for _, m in events if m.get("method") == "item/started" and m["params"]["item"]["type"] in ("commandExecution", "fileChange")]
                data = report["sessions"][n]
                data.update(terminalStatus=terminal["status"], wallSeconds=round(time.monotonic()-start, 3),
                    interruptTrigger=trigger, usage=usage[-1] if usage else None, usageEventCount=len(usage),
                    usageCompleteness="partial_or_unknown" if interrupt else "completed_turn", nativeToolCount=len(native),
                    actionCounts={tool["name"]: sum(a["tool"] == tool["name"] for a in broker.actions) for tool in tools()},
                    publicTestExitCodes=[a["exitCode"] for a in broker.actions if "exitCode" in a])
                check(n + "_terminal", terminal["status"] == ("interrupted" if interrupt else "completed") and (not interrupt or trigger is not None))
                check(n + "_only_scoped_tools", not native and broker.active == 0)
                if not interrupt:
                    check(n + "_public_command_executed", any(a.get("tool") == "poc_run_public_tests"
                        and a.get("success") and a.get("exitCode") == 0 for a in broker.actions))
                return events

            first_broker = make_broker("first")
            first_isolation = isolation("first", first_broker)
            report["sessions"]["first"] = {"isolation": first_isolation, "usage": None}
            check("first_isolation", first_isolation["status"] == "PASS")
            public_preflight = first_broker.public_tests()
            report["baselinePublicPreflight"] = {"exitCode": public_preflight["exitCode"]}
            check("public_command_preflight", public_preflight["exitCode"] == 1)
            baseline = parent["baselineEvaluation"] if parent else evaluate("baseline", first_broker)
            report["baselineEvaluation"] = baseline
            check("baseline_has_bug", baseline["passed"] < baseline["tests"] == 14)
            if parent:
                repos["first"].rename(repos["first"].parent / "preflight-only")
                shutil.copytree(continue_from / "interrupted_snapshot", repos["first"])
                shutil.copytree(continue_from / "interrupted_snapshot", out / "interrupted_snapshot")
                report["snapshot"] = parent["snapshot"]
                report["sessions"]["first"] = parent["sessions"]["first"]
                # Preserve original timestamps/evidence, explicitly marked as inherited.
                for filename in ("first-events.jsonl", "first-tools.jsonl", "first-config.toml"):
                    shutil.copyfile(continue_from / filename, out / filename)
                check("continued_snapshot_matches", hashes(repos["first"]) == parent["snapshot"]["fileHashes"])
            else:
                with session("first") as server:
                    thread = begin(server, "first")
                    if not live:
                        report["completion"] = "PREFLIGHT_ONLY"
                        return out, report
                    events = drive(server, "first", thread, first_broker, TASK, interrupt=True)
                    first_broker.runner.assert_stopped()
                    report["snapshot"] = quiescent_snapshot(server, repos["first"], out / "interrupted_snapshot", events)
                    check("agent_changed_source", first_broker.read("intervals.py") != BUGGY)
                    check("snapshot_tests_intact", first_broker.read("test_public.py") == PUBLIC)
                    check("snapshot_writers_stopped", first_broker.active == 0 and report["snapshot"]["status"] == "PASS")
            for n in ("repo_only", "markdown"):
                target = repos[n].resolve()
                if target.parent.parent != runtime.resolve() or target.name != "workspace":
                    raise RuntimeError("Unsafe temporary clone target")
                # Keep the disposable preflight repo: Git object files can carry
                # Windows read-only attributes, making rmtree unnecessarily brittle.
                target.rename(target.parent / "preflight-only")
                shutil.copytree(out / "interrupted_snapshot", target)
            check("two_identical_copies", hashes(repos["repo_only"]) == hashes(repos["markdown"]) == report["snapshot"]["fileHashes"])
            context = ("# Explicit prior session context\n\nOriginal task:\n\n" + TASK
                + "\n\nThe previous turn was interrupted after a completed poc_write_file tool action. Its server has exited and no broker/container write is active.\n\n"
                + "Observed tool counts:\n```json\n" + json.dumps(report["sessions"]["first"]["actionCounts"]) + "\n```\n\n"
                + "Actual source diff at interruption:\n```diff\n" + "".join(difflib.unified_diff(BUGGY.splitlines(True),
                    first_broker.read("intervals.py").splitlines(True), fromfile="baseline/intervals.py", tofile="snapshot/intervals.py"))
                + "```\n\nObserved public test exit codes: " + json.dumps(report["sessions"]["first"]["publicTestExitCodes"])
                + ". Task completion has not been certified. Inspect the snapshot and run tests.\n")
            (out / "handoff.md").write_text(context, encoding="utf-8")
            for n in ("repo_only", "markdown"):
                broker = make_broker(n)
                test = isolation(n, broker)
                report["sessions"][n] = {"isolation": test, "usage": None}
                check(n + "_isolation", test["status"] == "PASS")
                # Isolation probes do not alter repository bytes.
                check(n + "_same_start_state", hashes(repos[n]) == report["snapshot"]["fileHashes"])
                with session(n) as server:
                    thread = begin(server, n)
                    prompt = TASK + ("\n\nContent explicitly read by client from handoff.md:\n\n" + context if n == "markdown" else "")
                    events = drive(server, n, thread, broker, prompt)
                    broker.runner.assert_stopped()
                    report["sessions"][n]["snapshot"] = quiescent_snapshot(server, repos[n], out / (n + "_final"), events)
                report["sessions"][n]["independentEvaluation"] = evaluate(n, broker)
                check(n + "_hidden_tests", report["sessions"][n]["independentEvaluation"]["passed"] == 14)
                check(n + "_public_tests_unchanged", broker.read("test_public.py") == PUBLIC)
            check("hidden_tests_unchanged", hashes(evaluator) == hidden_hash)
            check("all_containers_stopped", all(not b.active and not b.runner.active for b in brokers))
            report["completion"] = "COMPLETE"
    except Exception as exc:
        report["stop"] = {"exception": type(exc).__name__}
        if isinstance(exc, RuntimeError):
            report["stop"]["reason"] = str(exc)
        if isinstance(exc, subprocess.CalledProcessError):
            report["stop"]["exitCode"] = exc.returncode
            report["stop"]["command"] = Path(exc.cmd[0]).name
        print("STOP:", type(exc).__name__, flush=True)
    finally:
        for broker in brokers:
            broker.close()
        save()
    return out, report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--continue-from", type=Path, help="Reuse one verified interrupted run; starts only the two new threads")
    args = parser.parse_args()
    folder, result = run(args.live, args.continue_from)
    print("Artifacts:", folder.relative_to(ROOT))
    raise SystemExit(1 if "stop" in result else 0)

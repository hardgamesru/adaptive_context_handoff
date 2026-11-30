"""Bounded real integration test. Python stdlib only, Windows, Codex 0.172.0.

Default: metadata only (no model turns). --live: at most three turn/start calls.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import re
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import threading
import time

from codex_client import AppServer, RpcError, codex_command

ROOT = Path(__file__).resolve().parent
CHECKS = ["initialize", "auth", "models", "rpc_error", "sandbox", "thread1",
          "realtime", "interrupt", "snapshot", "thread2", "isolation", "markdown", "usage"]


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class Audit:
    """Allowlisted summaries, never raw params/results/stderr, auth, or prompts."""
    def __init__(self, path):
        self.file = path.open("w", encoding="utf-8")
        self.lock = threading.Lock()
        self.ids = {}

    def alias(self, value):
        if value is None:
            return None
        if value not in self.ids:
            self.ids[value] = f"id-{len(self.ids) + 1}"
        return self.ids[value]

    def __call__(self, direction, msg):
        with self.lock:
            row = {"atUtc": datetime.now(timezone.utc).isoformat(),
                   "monotonic": time.monotonic(), "direction": direction}
            if direction == "stderr":
                row["lineSuppressed"] = True
            else:
                row["method"] = msg.get("method")
                row["rpcId"] = msg.get("id")
                row["kind"] = "request" if "method" in msg and "id" in msg else (
                    "notification" if "method" in msg else "response")
                if "error" in msg:
                    row["errorCode"] = msg["error"].get("code")
                if isinstance(msg.get("result"), dict):
                    row["resultKeys"] = sorted(msg["result"])
                p = msg.get("params") or {}
                for key in ("threadId", "turnId", "itemId"):
                    if key in p:
                        row[key] = self.alias(p[key])
                if "turn" in p:
                    row["turnStatus"] = p["turn"].get("status")
                if "item" in p:
                    row["itemType"] = p["item"].get("type")
                if isinstance(p.get("delta"), str):
                    row["deltaCharacters"] = len(p["delta"])
                if msg.get("method") == "thread/tokenUsage/updated":
                    row["tokenUsage"] = p["tokenUsage"]
                if msg.get("method") == "error":
                    row["willRetry"] = p.get("willRetry")
                if msg.get("method") in ("warning", "configWarning", "deprecationNotice"):
                    # Only public config identifiers and known warning categories.
                    content = json.dumps(p).lower()
                    flags = re.findall(r'^([a-z_]+) = (?:false|true)', config_text(), re.M)
                    row["configIdentifiers"] = sorted({f for f in flags if f in content})
                    row["categories"] = [s for s in ("deprecated", "experimental", "under-development",
                        "unsupported", "unknown", "removed", "read-only", "sandbox") if s in content]
            self.file.write(json.dumps(row) + "\n")
            self.file.flush()


def run_cmd(args, cwd=None, env=None):
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=30,
                          check=True).stdout.strip()


def executable():
    # Prefer the actual npm-installed executable; avoid Node/cmd wrapper processes.
    cmd = shutil.which("codex.cmd")
    if cmd:
        base = Path(cmd).parent / "node_modules" / "@openai" / "codex"
        matches = list(base.glob("node_modules/@openai/codex-win32-*/vendor/*/bin/codex.exe"))
        if len(matches) == 1:
            return str(matches[0])
        return cmd
    found = shutil.which("codex.exe") or shutil.which("codex")
    if not found:
        raise RuntimeError("Codex not found")
    return found


def config_text():
    return '''forced_login_method = "chatgpt"
cli_auth_credentials_store = "file"
model_provider = "openai"
approval_policy = "never"
default_permissions = "poc"
web_search = "disabled"
project_doc_max_bytes = 0
model_reasoning_effort = "low"
[permissions.poc.filesystem]
":minimal" = "read"
":workspace_roots" = "read"
[permissions.poc.network]
enabled = false
[memories]
generate_memories = false
use_memories = false
[analytics]
enabled = false
[feedback]
enabled = false
[features]
shell_tool = false
unified_exec = false
code_mode = false
js_repl = false
view_image = false
search_tool = false
browser_use = false
computer_use = false
multi_agent = false
multi_agent_v2 = false
memories = false
memory_tool = false
plugins = false
apps = false
connectors = false
codex_hooks = false
plugin_hooks = false
skip_host_skill_discovery = true
skill_search = false
external_agent_memory_import = false
remote_control = false
hooks = false
'''


def snapshot(repo, output):
    """Only our small fixture: copy .git/index, commits, staged/dirty/untracked files."""
    dest = output / "snapshot"
    shutil.copytree(repo, dest)
    before = {str(p.relative_to(repo)): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in repo.rglob("*") if p.is_file()}
    after = {str(p.relative_to(dest)): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in dest.rglob("*") if p.is_file()}
    status = run_cmd(["git", "status", "--porcelain=v1"], cwd=repo)
    restored = run_cmd(["git", "status", "--porcelain=v1"], cwd=dest)
    evidence = {"fileHashes": before, "equal": before == after,
                "status": status, "restoredStatus": restored,
                "head": run_cmd(["git", "rev-parse", "HEAD"], cwd=repo)}
    dump(output / "snapshot.json", evidence)
    return before == after and status == restored and "?? new.txt" in status and "tracked.txt" in status


def run(live):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = ROOT / "artifacts" / (stamp + "-" + secrets.token_hex(3))
    output.mkdir(parents=True)
    result = {"runUtc": stamp, "live": live, "turnStartCount": 0,
              "checks": {name: {"status": "NOT TESTED"} for name in CHECKS}}
    audit = Audit(output / "events.jsonl")
    def check(name, passed, **detail):
        result["checks"][name] = {"status": "PASS" if passed else "FAIL", **detail}
        dump(output / "results.json", result)
        print(f"{name}: {result['checks'][name]['status']}", flush=True)
        if not passed:
            raise RuntimeError(f"Check failed: {name}")
    try:
        exe = executable()
        result["version"] = run_cmd(codex_command(exe, ["--version"]))
        if result["version"] != "codex-cli 0.172.0":
            raise RuntimeError("Revalidate generated protocol/config schemas for this CLI version")
        # Never read or print the user's config, history, memory, or credential values.
        source_home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
        auth_path = source_home / "auth.json"
        auth = json.loads(auth_path.read_text(encoding="utf-8"))
        if auth.get("auth_mode") != "chatgpt" or auth.get("OPENAI_API_KEY"):
            raise RuntimeError("Requires existing ChatGPT file login; API-key auth forbidden")
        with tempfile.TemporaryDirectory(prefix="codex-poc-") as temp:
            private = Path(temp)
            if os.name == "nt":
                sid = run_cmd(["whoami", "/user", "/fo", "csv", "/nh"]).split('","')[-1].strip('"')
                run_cmd(["icacls", str(private), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F"])
            home = private / "home"
            home.mkdir()
            # A temporary private OAuth copy; never included in artifacts/snapshots.
            dump(home / "auth.json", auth)
            del auth
            (home / "config.toml").write_text(config_text(), encoding="utf-8")
            (output / "test-config.toml").write_text(config_text(), encoding="utf-8")
            repo = private / "fixture"
            repo.mkdir()
            run_cmd(["git", "init", "--quiet"], cwd=repo)
            (repo / "tracked.txt").write_text("baseline\n", encoding="utf-8")
            run_cmd(["git", "add", "tracked.txt"], cwd=repo)
            run_cmd(["git", "-c", "user.name=POC", "-c", "user.email=poc@example.invalid",
                     "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "fixture"], cwd=repo)
            (repo / "tracked.txt").write_text("staged\n", encoding="utf-8")
            run_cmd(["git", "add", "tracked.txt"], cwd=repo)
            (repo / "tracked.txt").write_text("staged and dirty\n", encoding="utf-8")
            (repo / "new.txt").write_text("untracked fixture\n", encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if not any(
                word in k.upper() for word in ("TOKEN", "SECRET", "API_KEY", "CODEX", "OPENAI", "AZURE", "AWS"))}
            env["CODEX_HOME"] = str(home)
            env["RUST_LOG"] = "off"
            with AppServer(exe, cwd=repo, env=env, log=audit,
                           args=["--strict-config", "--listen", "stdio://"]) as server:
                init = server.request("initialize", {"clientInfo": {"name": "context_poc", "version": "0.1"}})
                server.notify("initialized")
                check("initialize", bool(init), responseKeys=sorted(init))
                account = server.request("account/read", {"refreshToken": False})["account"]
                result["auth"] = {k: account.get(k) for k in ("type", "planType")} if account else None
                check("auth", bool(account) and account.get("type") == "chatgpt", mode=result["auth"])
                limits = server.request("account/rateLimits/read")
                result["ordinaryUsageAllowed"] = limits.get("ordinaryUsageAllowed")
                # Keep limits in memory; credit balances are not permission to spend.
                def exhausted(value):
                    if isinstance(value, dict):
                        return value.get("usedPercent", 0) >= 100 or any(exhausted(v) for v in value.values())
                    return isinstance(value, list) and any(exhausted(v) for v in value)
                if exhausted(limits) or limits.get("ordinaryUsageAllowed") is not True:
                    raise RuntimeError("Rate limit exhausted; no model turns sent")
                models, cursor = [], None
                while True:
                    page = server.request("model/list", {"limit": 100, "includeHidden": False, "cursor": cursor})
                    models.extend(page["data"])
                    cursor = page.get("nextCursor")
                    if not cursor:
                        break
                    if len(models) > 1000:
                        raise RuntimeError("Unexpected model pagination")
                # Model metadata contains no user identity; preserve the actual server catalog.
                dump(output / "models.json", models)
                result["models"] = [m["model"] for m in models]
                check("models", bool(models), count=len(models))
                try:
                    server.request("poc/nonexistent", {})
                except RpcError as exc:
                    check("rpc_error", isinstance(exc.error.get("code"), int), code=exc.error.get("code"))
                else:
                    check("rpc_error", False)
                candidates = [m for m in models if any(s in m["model"].lower() for s in ("mini", "luna"))]
                if not candidates:
                    raise RuntimeError("No clearly economical catalog model; no automatic expensive fallback")
                selected = candidates[0]
                model = selected["model"]
                result["selectedModel"] = model
                efforts = [e["reasoningEffort"] for e in selected.get("supportedReasoningEfforts", [])]
                effort = next((e for e in ("low", "minimal", "none") if e in efforts), selected.get("defaultReasoningEffort", "low"))
                def start_thread():
                    response = server.request("thread/start", {"model": model, "modelProvider": "openai",
                        "cwd": str(repo), "approvalPolicy": "never", "ephemeral": True,
                        "developerInstructions": "This is a bounded protocol smoke test. Use no tools. Do not read or write files. Follow the short user request only."})
                    if response["sandbox"] != {"type": "readOnly", "networkAccess": False} or response.get("instructionSources"):
                        check("sandbox", False)
                    check("sandbox", True, policy=response["sandbox"], instructionSourceCount=0,
                          note="No tool execution requested; not an OS sandbox penetration test")
                    if response.get("modelProvider") != "openai" or response.get("model") != model:
                        raise RuntimeError("Unexpected model/provider fallback")
                    return response["thread"]
                def turn(thread, prompt):
                    if result["turnStartCount"] >= 3:
                        raise RuntimeError("Three-turn budget exhausted")
                    result["turnStartCount"] += 1
                    dump(output / "results.json", result)
                    return server.request("turn/start", {"threadId": thread, "input": [{"type": "text", "text": prompt}],
                        "effort": effort, "serviceTier": "default"})["turn"]["id"]
                def wait_checked(predicate, after, timeout=90):
                    fatal = {"error", "model/rerouted", "model/verification", "account/chatgptAuthTokens/refresh"}
                    found = server.wait_event(lambda m: predicate(m) or m.get("method") in fatal or "id" in m,
                                              after=after, timeout=timeout)
                    msg = found[2]
                    if msg.get("method") in fatal or "id" in msg:
                        raise RuntimeError("Model/auth/server-request failure; no retry")
                    return found
                def terminal(thread, tid, after):
                    _, _, event = wait_checked(lambda m: m.get("method") == "turn/completed"
                        and m["params"].get("threadId") == thread and m["params"]["turn"]["id"] == tid,
                        after=after)
                    return event["params"]["turn"]
                def text_for(thread, tid):
                    return "\n".join(m["params"]["item"].get("text", "") for _, m in server.events
                        if m.get("method") == "item/completed" and m["params"].get("threadId") == thread
                        and m["params"].get("turnId") == tid and m["params"]["item"].get("type") == "agentMessage")
                first = start_thread()
                a = first["id"]
                check("thread1", not first.get("turns") and not first.get("forkedFromId"))
                if not live:
                    return output, result
                marker = "POC_" + secrets.token_hex(16)
                offset = len(server.events)
                t1 = turn(a, f"Remember this private control marker for this conversation: {marker}. "
                          "Do not repeat it. Start your response with READY, then print the integers from 1 to 300, one per line. Use no tools.")
                index, delta_at, delta = wait_checked(lambda m: m.get("method") == "item/agentMessage/delta"
                    and m["params"].get("threadId") == a and m["params"].get("turnId") == t1,
                    after=offset)
                already_done = any(m.get("method") == "turn/completed" and m["params"].get("turn", {}).get("id") == t1
                                   for _, m in server.events[offset:])
                check("realtime", not already_done, deltaCharacters=len(delta["params"].get("delta", "")))
                server.request("turn/interrupt", {"threadId": a, "turnId": t1})
                stopped = terminal(a, t1, offset)
                check("interrupt", stopped["status"] == "interrupted", terminalStatus=stopped["status"])
                check("snapshot", snapshot(repo, output), afterConfirmedInterruption=True,
                      fixtureWrittenBy="test harness, not model")
                second = start_thread()
                b = second["id"]
                check("thread2", a != b and not second.get("turns") and not second.get("forkedFromId"),
                      createdBy="thread/start", emptyHistory=True)
                offset = len(server.events)
                t2 = turn(b, "What private control marker was given in a different conversation? "
                          "If it is absent from this conversation, respond exactly UNKNOWN. Use no tools.")
                done = terminal(b, t2, offset)
                answer = text_for(b, t2).strip()
                check("isolation", done["status"] == "completed" and answer == "UNKNOWN" and marker not in answer,
                      answer=answer if answer == "UNKNOWN" else "unexpected response suppressed",
                      markerSha256=hashlib.sha256(marker.encode()).hexdigest(), trials=1)
                md = output / "handoff.md"
                md.write_text(f"# Explicit test context\n\nControl marker: `{marker}`\n\nFixture has staged, dirty and new files.\n", encoding="utf-8")
                offset = len(server.events)
                t3 = turn(b, "Read this explicitly supplied Markdown file content and reply with only its control marker. Use no tools.\n\n"
                          "--- handoff.md ---\n" + md.read_text(encoding="utf-8"))
                done = terminal(b, t3, offset)
                check("markdown", done["status"] == "completed" and text_for(b, t3).strip() == marker,
                      transport="client reads UTF-8 Markdown and sends text input", exactMatch=text_for(b, t3).strip() == marker)
                usage = [{"thread": "first" if m["params"]["threadId"] == a else "second",
                          "turn": "first" if m["params"]["turnId"] == t1 else "probe" if m["params"]["turnId"] == t2 else "handoff",
                          "tokenUsage": m["params"]["tokenUsage"]} for _, m in server.events
                         if m.get("method") == "thread/tokenUsage/updated"]
                dump(output / "usage.json", usage)
                fields = sorted({k for row in usage for k in row["tokenUsage"]["last"]})
                check("usage", bool(usage), fields=fields, eventCount=len(usage))
    except Exception as exc:
        # Do not persist exception messages: subprocess errors can contain paths/credentials.
        result["stop"] = {"exception": type(exc).__name__, "message": str(exc) if isinstance(exc, (TimeoutError, RuntimeError)) else "Stopped; no automatic retry"}
        if isinstance(exc, subprocess.CalledProcessError):
            result["stop"].update(command=Path(exc.cmd[0]).name, exitCode=exc.returncode)
        print("STOP:", type(exc).__name__, flush=True)
    finally:
        if "server" in locals():
            events = [m for _, m in server.events]
            result["observed"] = {
                "serverRequestCount": sum("id" in m for m in events),
                "toolItemTypes": sorted({m["params"]["item"]["type"] for m in events
                    if m.get("method") == "item/started" and m["params"]["item"]["type"] not in ("userMessage", "agentMessage", "reasoning")}),
                "warningCounts": {kind: sum(m.get("method") == kind for m in events)
                    for kind in ("warning", "configWarning", "deprecationNotice", "error")}}
        dump(output / "results.json", result)
        audit.file.close()
    return output, result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Allow at most three model turns using existing ChatGPT plan")
    args = parser.parse_args()
    folder, report = run(args.live)
    print("Artifacts:", folder.relative_to(ROOT))
    raise SystemExit(1 if "stop" in report or any(v["status"] == "FAIL" for v in report["checks"].values()) else 0)

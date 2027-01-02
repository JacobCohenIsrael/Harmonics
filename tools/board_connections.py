"""Host connections. Only trusted adapter code defines endpoints and operations."""
from contextlib import contextmanager
from dataclasses import dataclass
import http.client
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Callable, ContextManager

MAX_BYTES = 2_000_000


class ReadError(Exception):
    """A safe diagnostic that may be printed to the user."""


class TemporaryReadError(ReadError):
    """A transient transport error safe to retry with the same profile."""


def require(ok, reason="Unexpected board response"):
    if not ok:
        raise ReadError(reason)


@dataclass(frozen=True)
class Connection:
    """Pair an authenticated read channel with the provider's wire-format reader."""
    open_channel: Callable[[], ContextManager]
    fetch: Callable

    def read(self, *scope):
        with self.open_channel() as request:
            return self.fetch(*scope, request)


def select_connection(profiles, name):
    # Missing auth must never cause fallback to the user's other accounts.
    require(name in profiles, "Unsupported connection for this board provider")
    return profiles[name]


@contextmanager
def https_get(host, authorization):
    """Bind a host and auth supplier once. Each call is a single GET with no redirects."""
    require(re.fullmatch(r"[a-zA-Z0-9.-]+", host), "Invalid HTTPS host")

    def read(path):
        require(isinstance(path, str) and path.startswith("/") and not path.startswith("//")
                and "#" not in path and "\\" not in path and all(32 < ord(c) < 127 for c in path),
                "Expected a relative board API path")
        headers = {"Authorization": authorization()}
        conn = http.client.HTTPSConnection(host, timeout=20)
        try:
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            if response.status in (408, 429, 500, 502, 503, 504):
                raise TemporaryReadError("Board service temporarily unavailable")
            require(response.status == 200, f"Board read failed (HTTP {response.status})")
            raw = response.read(MAX_BYTES + 1)
            require(len(raw) <= MAX_BYTES, "Board response too large")
            return json.loads(raw)
        finally:
            conn.close()

    yield read


def mcp_failure(error):
    # Classify only explicit error envelopes. A card title cannot request retries.
    if re.search(r"\b429\b|rate[ _-]?limit|too many requests|timed?[ _-]?out|temporarily unavailable",
                 json.dumps(error), re.I):
        raise TemporaryReadError("Board service temporarily unavailable")
    raise ReadError("Board read failed. Check connector access.")


@contextmanager
def temporary_workspace(prefix):
    # On Windows an exiting child can briefly hold its cwd open. Cleanup
    # must never turn a successful MCP write into an apparent failed write.
    directory = tempfile.TemporaryDirectory(prefix=prefix)
    try:
        yield directory.name
    finally:
        for delay in (0, .1, .3, 1, 2):
            if delay:
                time.sleep(delay)
            try:
                directory.cleanup()
                break
            except PermissionError:
                if delay == 2:
                    print("Temporary CLI workspace remained locked after shutdown", flush=True)


@contextmanager
def codex_apps(tool, action):
    """Use the signed-in Codex Apps transport. No prompts, CLI worker or approval replies."""
    executable = shutil.which("codex")
    require(executable, "Codex CLI is required for MCP access")
    keep = set("SYSTEMROOT WINDIR USERPROFILE HOME HOMEDRIVE HOMEPATH LOCALAPPDATA APPDATA PATH "
               "PATHEXT TEMP TMP TMPDIR USERNAME USER PROGRAMDATA PROGRAMFILES PROGRAMFILES(X86) "
               "COMSPEC LANG LC_ALL OS SYSTEMDRIVE".split())
    with temporary_workspace("harmonics-read-") as cwd:
        process = subprocess.Popen(
            [executable, "--enable", "apps", "app-server", "--listen", "stdio://"],
            cwd=cwd, env={k: v for k, v in os.environ.items() if k.upper() in keep},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8")
        responses = queue.Queue()

        def listen():
            try:
                for line in process.stdout:
                    responses.put(json.loads(line))
            except (ValueError, OSError):
                pass
            finally:
                responses.put(None)

        threading.Thread(target=listen, daemon=True).start()

        def call(number, method, params):
            message = {"method": method, "params": params}
            if number:
                message["id"] = number
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
            deadline = time.monotonic() + 45
            while number:
                try:
                    reply = responses.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    raise TemporaryReadError("Codex Apps did not answer in time") from None
                if not reply:
                    raise TemporaryReadError("Codex Apps connection closed")
                if "method" in reply:
                    require("id" not in reply, "Connector requested interaction. Stopped.")
                elif reply.get("id") == number:
                    if "error" in reply:
                        mcp_failure(reply["error"])
                    require("result" in reply, "Codex Apps failed during " + method)
                    return reply["result"]

        try:
            call(1, "initialize", {"clientInfo": {"name": "harmonics_reader", "version": "1"},
                                   "capabilities": {"experimentalApi": True}})
            call(0, "initialized", {})
            thread = call(2, "thread/start", {"cwd": cwd, "ephemeral": True,
                          "sandbox": "read-only", "approvalPolicy": "never"})["thread"]["id"]

            sequence = 2

            def read(arguments):
                nonlocal sequence
                require(isinstance(arguments, dict) and "action" not in arguments,
                        "The MCP operation is fixed by the connection")
                sequence += 1
                result = call(sequence, "mcpServer/tool/call", {
                    "threadId": thread, "server": "codex_apps", "tool": tool,
                    "arguments": {**arguments, "action": action}})
                if result.get("isError"):
                    mcp_failure(result)
                payload = json.loads(result["content"][0]["text"])
                if isinstance(payload, dict) and payload.get("error"):
                    mcp_failure(payload)
                return payload

            yield read
        finally:
            try:
                process.stdin.close()
            except BrokenPipeError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            finally:
                process.stdout.close()

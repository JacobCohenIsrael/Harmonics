"""Run provider CLIs with no project access tools in disposable working directories."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from uuid import UUID

from board_connections import require, temporary_workspace

KEEP = set("SYSTEMROOT WINDIR USERPROFILE HOME HOMEDRIVE HOMEPATH LOCALAPPDATA APPDATA PATH "
           "PATHEXT TEMP TMP TMPDIR USERNAME USER PROGRAMDATA PROGRAMFILES PROGRAMFILES(X86) "
           "COMSPEC LANG LC_ALL OS SYSTEMDRIVE".split())


PROVIDERS = ("codex", "claude")


def command(index, model, effort, system):
    if index == 0:
        args = ["codex", "exec", "--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config",
                "--sandbox", "read-only", "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
                "-c", f'model_reasoning_effort="{effort}"', "-m", model]
        # No subagents, and none of the built-in file, patch or MCP functions that scripts could call.
        args.extend(["-c", "agents.enabled=false", "-c", "skills.include_instructions=false",
                     "-c", 'features.code_mode.excluded_tool_namespaces=["functions"]'])
        for feature in ("shell_tool", "unified_exec", "apps", "plugins", "hooks", "computer_use",
                        "image_generation", "multi_agent", "shell_snapshot", "view_image", "browser_use",
                        "in_app_browser", "goals", "memories", "sleep_tool", "skill_search", "tool_suggest"):
            args.extend(["--disable", feature])
        return args + ["-"]
    require(index == 1, "Unexpected worker")
    return ["claude", "-p", "--output-format", "json", "--no-session-persistence", "--safe-mode",
            "--restricted", "--tools", "", "--strict-mcp-config", "--permission-mode", "dontAsk",
            "--permission-prompts", "none", "--model", model, "--effort", effort,
            "--system-prompt", system]


def no_global_instructions():
    """Codex adds these files to every session and has no option to skip them."""
    for name in ("AGENTS.md", "AGENTS.override.md"):
        path = Path.home()/".codex"/name
        require(not path.exists() or (path.is_file() and not path.read_bytes().strip()),
                "Codex would add ~/.codex/" + name + " to this worker's approved input. "
                "Move that file away while Harmonics uses Codex")


def invoke(args, prompt, timeout):
    args = list(args)
    if args[0] == "codex":
        no_global_instructions()
    args[0] = shutil.which(args[0])
    require(args[0], "Missing signed-in CLI")
    env = {k: v for k, v in os.environ.items() if k.upper() in KEEP}
    with temporary_workspace("harmonics-worker-") as cwd:
        result = subprocess.run(args, input=prompt, text=True, encoding="utf-8", cwd=cwd, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)
        require(result.returncode == 0 and len(result.stdout) <= 100_000, "CLI failed or returned oversized output")
        return result.stdout


def codex_reply(output, model):
    events = [json.loads(line) for line in output.splitlines() if line.strip()]
    events = [e for e in events if not (e.get("type") == "item.completed" and
                                        e.get("item", {}).get("type") == "reasoning")]
    require([e["type"] for e in events] == ["thread.started", "turn.started", "item.completed", "turn.completed"],
            "Unexpected Codex activity")
    item = events[2]["item"]
    require(item["type"] == "agent_message", "Unexpected Codex item")
    return events[0]["thread_id"], model, json.loads(item["text"])


def claude_reply(output, pattern):
    result = json.loads(output)
    require(result["type"] == "result" and result["subtype"] == "success" and not result["is_error"] and
            not result["permission_denials"] and result["num_turns"] == 1, "Unexpected Claude activity")
    models = result["modelUsage"]
    require(len(models) == 1, "Expected one worker model")
    model = next(iter(models))
    require(re.fullmatch(pattern, model) and models[model]["webSearchRequests"] == 0,
            "Unexpected worker model or web access")
    return result["session_id"], model, json.loads(result["result"])


def ask(profile, system, prompt, timeout):
    """One tool-free session with exactly the approved model. Codex cannot report which model answered."""
    require(profile["provider"] in PROVIDERS, "Unknown provider")
    index, model = PROVIDERS.index(profile["provider"]), profile["model"]
    output = invoke(command(index, model, profile["effort"], system), prompt, timeout)
    session, used, answer = claude_reply(output, re.escape(model)) if index else codex_reply(output, model)
    return dict(session=str(UUID(session)), model=used, effort=profile["effort"],
                basis="reported" if index else "requested"), answer

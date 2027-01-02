"""Run one trusted provider against a named, external project profile."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import trello_read
from board_connections import ReadError, require

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home() / ".harmonics"


def trello_scope(scope, connection):
    require(connection in trello_read.CONNECTIONS, "Unsupported Trello connection")
    require(set(scope) == {"board_id", "workspace_id"} and
            all(re.fullmatch("[a-f0-9]{24}", v) for v in scope.values()),
            "Expected full Trello board and workspace IDs")
    return {"HARMONICS_TRELLO_BOARD_ID": scope["board_id"],
            "HARMONICS_TRELLO_WORKSPACE_ID": scope["workspace_id"],
            "HARMONICS_TRELLO_CONNECTION": connection}


# Paths and executable choices belong to the adapter, never to external JSON.
PROVIDERS = {"trello": (trello_scope, "compose.trello.yaml", "trello_read.py", trello_read.docker_env)}


def load_project(name):
    require(re.fullmatch("[a-z0-9][a-z0-9_-]{0,62}", name), "Invalid project name")
    projects = (HOME / "projects").resolve()
    path = (projects / (name + ".json")).resolve()
    require(path.parent == projects and ROOT not in path.parents, "Project must be outside the checkout")
    profile = json.loads(path.read_text(encoding="utf-8-sig"))
    require(isinstance(profile, dict) and set(profile) == {"provider", "connection", "scope"},
            "Expected provider, connection and scope only")
    require(profile["provider"] in PROVIDERS, "Unsupported provider")
    validate, overlay, reader, docker_env = PROVIDERS[profile["provider"]]
    scope = profile["scope"]
    require(isinstance(scope, dict) and all(isinstance(v, str) for v in scope.values()), "Invalid scope")
    require(isinstance(profile["connection"], str), "Invalid connection")
    return validate(scope, profile["connection"]), overlay, reader, docker_env


def run(name, action):
    require(action in ("up", "check", "read", "watch"), "Unknown action")
    settings, overlay, reader, docker_env = load_project(name)
    if action == "up":
        command = ["docker", "compose", "-f", "compose.yaml", "-f", overlay, "up", "--build", "-d", "--wait"]
        env = docker_env()
    else:
        command = [sys.executable, "-B", str(ROOT / "tools" / reader)]
        if action != "read":
            command.append("--" + action)
        env = os.environ.copy()
    env.update(settings)
    return subprocess.run(command, cwd=ROOT, env=env).returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("action", choices=("up", "check", "read", "watch"))
    args = parser.parse_args()
    try:
        sys.exit(run(args.project, args.action))
    except (ReadError, OSError, ValueError, TypeError):
        sys.exit("Cannot start project. Check the private profile, provider and local dependencies.")
    except KeyboardInterrupt:
        sys.exit(130)

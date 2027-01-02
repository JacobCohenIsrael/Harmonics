"""Run one trusted provider against a named, external project profile."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from board_connections import ReadError, require
import trello_board
from trello_board import TrelloBoard

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home() / ".harmonics"


# Paths and executable choices belong to the provider, never to external JSON.
PROVIDERS = {"trello": TrelloBoard}


def earlier_study(policy):
    """Design studies saved without a project are from before other providers existed."""
    return trello_board.earlier_study(policy)


def board_lock():
    """One reader per OS user. The name predates other providers and keeps older tools excluded."""
    return HOME / "trello-reader"


def load_project(name):
    """Return the board of a named private profile, with its one chosen connection."""
    require(re.fullmatch("[a-z0-9][a-z0-9_-]{0,62}", name), "Invalid project name")
    projects = (HOME / "projects").resolve()
    path = (projects / (name + ".json")).resolve()
    require(path.parent == projects and ROOT not in path.parents, "Project must be outside the checkout")
    profile = json.loads(path.read_text(encoding="utf-8-sig"))
    require(isinstance(profile, dict) and set(profile) == {"provider", "connection", "scope"},
            "Expected provider, connection and scope only")
    require(profile["provider"] in PROVIDERS, "Unsupported provider")
    scope = profile["scope"]
    require(isinstance(scope, dict) and all(isinstance(v, str) for v in scope.values()), "Invalid scope")
    require(isinstance(profile["connection"], str), "Invalid connection")
    return PROVIDERS[profile["provider"]](scope, profile["connection"])


def run(name, action):
    require(action in ("up", "check", "read", "watch"), "Unknown action")
    board = load_project(name)
    if action == "up":
        command = ["docker", "compose", "-f", "compose.yaml", "-f", board.overlay, "up", "--build", "-d", "--wait"]
        env = board.docker_env()
    else:
        command = [sys.executable, "-B", str(ROOT / "tools" / board.script)]
        if action != "read":
            command.append("--" + action)
        env = os.environ.copy()
    env.update(board.settings())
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

"""Resolve development roles from trusted station settings, never tracker text."""
import re

from board_connections import require
from stage_flow import route_names

ACTORS = {"codex": "Codex CLI", "claude": "Claude CLI"}


def resolve(policy):
    route = policy["route"]
    route_names(route)
    steps = route["steps"]
    require(len(steps) == 2, "Expected implementation and review stages")
    choices = [k for k in ACTORS if k in policy]
    require(choices, "No worker profiles configured")
    for key in choices:
        profile = policy[key]
        require(isinstance(profile, dict) and isinstance(profile.get("model"), str)
                and re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,70}", profile["model"])
                and profile.get("effort") in ("low", "medium", "high"), "Invalid worker profile")

    explicit = {ACTORS[key]: key for key in choices}
    workers = []
    for step in steps:
        name = step["worker"]
        require(name == "Auto" or name in explicit, "Unknown worker or missing approved profile")
        workers.append(explicit.get(name))
    for i in range(2):
        if workers[i] is None:
            other = workers[1-i]
            workers[i] = next((k for k in choices if other and policy[k]["model"] != policy[other]["model"]),
                              choices[0])
    return [dict(role=role, provider=k, actor=ACTORS[k], model=policy[k]["model"], effort=policy[k]["effort"])
            for role, k in zip(("implementation", "review"), workers, strict=True)]


def route_for(policy, assignments):
    return dict(policy["route"], steps=[dict(step, worker=worker["actor"])
                                       for step, worker in zip(policy["route"]["steps"], assignments, strict=True)])

"""Resolve development roles from trusted station settings, never tracker text."""
import re

from board_connections import require
from stage_flow import route_names

ACTORS = {"codex": "Codex CLI", "claude": "Claude CLI"}
LABELS = {"cross-provider": "Cross-provider review", "cross-model": "Cross-model review"}
RULE = ("Implementation and review need two different models. Configure a second model, "
        "preferably from another provider")
# These names follow whatever the provider currently ships, so they cannot prove which model ran.
FLOATING = {"claude", "gpt", "codex", "sonnet", "opus", "haiku", "fable", "latest", "default", "best", "opusplan"}


def release(model):
    """One name per model, used only to compare. Cloud prefixes, dates, -latest, -v1, 5.6 and 5-6,
    and 5 and 5.0 are spellings of the same release. Other versions stay different."""
    name = re.sub(r"^(?:[a-z-]+\.)?(?:anthropic|openai)\.", "", model.strip().lower())
    # After a date, a cloud revision such as -v2:0 describes the same dated release.
    name = re.sub(r"(\d{8})-v\d+(?::\d+)?$", r"\1", name)
    name = re.sub(r"(?:[-@](?:\d{8}|\d{4}-\d{2}-\d{2}|latest|v1(?::\d+)?))+$", "", name)
    name = re.sub(r"(?<=\d)\.(?=\d)", "-", name)
    return re.sub(r"(?<=\d)-0(?=-\D|$)", "", name)


def exact_model(model):
    require(isinstance(model, str), "Invalid worker profile")
    name = release(re.sub(r"\[[^\]]*\]$", "", model.strip().lower())).removeprefix("claude-")
    # Without any version number, -latest follows whatever ships next.
    floating = name in FLOATING or ("-latest" in model.lower() and not re.search(r"\d", name))
    require(not floating, "A model alias can change or hide a repeated model. Use the exact model ID")
    return model


def profiles(policy):
    """List the approved models in order of preference.

    Jobs without "profiles" keep one profile per provider field and the order they were approved with.
    """
    if "profiles" in policy:
        require(not any(k in policy for k in ACTORS), "Use either profiles or the single provider fields")
        rows = policy["profiles"]
        require(isinstance(rows, list) and 1 <= len(rows) <= 12
                and all(isinstance(r, dict) and set(r) == {"name", "provider", "model", "effort"} for r in rows)
                and all(isinstance(r["name"], str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", r["name"])
                        and r["provider"] in ACTORS for r in rows)
                and len({r["name"] for r in rows}) == len(rows), "Invalid worker profiles")
    else:
        rows = [dict(name=k, provider=k, **{f: policy[k].get(f) for f in ("model", "effort")})
                if isinstance(policy[k], dict) else {}
                for k in ACTORS if k in policy]
    require(rows, "No worker profiles configured")
    for row in rows:
        exact_model(row.get("model"))
        require(re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,70}", row["model"])
                and row.get("effort") in ("low", "medium", "high"), "Invalid worker profile")
    return rows


def matching(rows, name):
    """A worker is a profile name, any profile of one CLI, or Auto for every profile."""
    found = [r for r in rows if name in ("Auto", r["name"], ACTORS[r["provider"]])]
    require(found, "Unknown worker or missing approved profile")
    return found


def same_model(a, b):
    return release(a["model"]) == release(b["model"])


def independence(author, reviewer):
    for worker in (author, reviewer):
        exact_model(worker["model"])
    require(not same_model(author, reviewer), RULE)
    return "cross-model" if author["actor"] == reviewer["actor"] else "cross-provider"


def saved_review(state):
    """Check the stored receipts again. A passed review must come from another model and session."""
    author, reports = state.get("implementation"), state["reports"]
    require(author and len(reports) == 2 and all(reports[0].get(k) == author.get(k)
            for k in ("actor", "model", "session")), "Saved implementation receipt changed")
    review = reports[1]
    require(author.get("session") and review.get("session") not in (None, author["session"]),
            "Saved review needs a separate session")
    relation = independence(author, review)
    # Receipts from before the relation was recorded have no label.
    require(review.get("independence", relation) == relation, "Saved review receipt changed")
    return review


def resolve(policy):
    route = policy["route"]
    route_names(route)
    steps = route["steps"]
    require(len(steps) == 2, "Expected implementation and review stages")
    rows = profiles(policy)
    authors, reviewers = (matching(rows, step["worker"]) for step in steps)
    pairs = [(a, r) for a in authors for r in reviewers if not same_model(a, r)]
    require(pairs, RULE)
    # Prefer another provider. Ties follow the configured order, never a provider name.
    chosen = min(pairs, key=lambda pair: pair[0]["provider"] == pair[1]["provider"])
    return [dict(role=role, provider=w["provider"], actor=ACTORS[w["provider"]], model=w["model"], effort=w["effort"])
            for role, w in zip(("implementation", "review"), chosen, strict=True)]


def feedback_reader(policy):
    """Choose the tool-free model that classifies playtest comments."""
    rows = profiles(policy)
    if "feedback_worker" in policy:
        return matching(rows, policy["feedback_worker"])[0]
    return rows[0]


def route_for(policy, assignments):
    return dict(policy["route"], steps=[dict(step, worker=worker["actor"])
                                       for step, worker in zip(policy["route"]["steps"], assignments, strict=True)])

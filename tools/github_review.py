"""GitHub review policy independent of the publisher. Text never grants authority."""
from datetime import datetime, timezone

from board_connections import require


def policy(info):
    if "github_review" not in info:
        require("github_app" not in info, "Configure the expected GitHub App author and reviewer")
        return None
    rule = info["github_review"]
    require(isinstance(rule, dict) and set(rule) == {"bot_id", "reviewer_id", "repository_id"}
            and all(type(value) is int and value > 0 for value in rule.values())
            and rule["bot_id"] != rule["reviewer_id"], "Invalid GitHub review policy")
    return rule


def verify_author(rule, pr):
    require(pr["user"]["type"] == "Bot" and pr["user"]["id"] == rule["bot_id"]
            and all(pr[k]["repo"]["id"] == rule["repository_id"] for k in ("head","base")),
            "Unexpected GitHub PR author or repository")


def approval(reviews, reviewer_id, head, ready_at):
    """Only the designated human's latest submitted review can approve this revision."""
    require(isinstance(reviews, list) and len(reviews) < 100, "Review history missing or potentially truncated")
    latest = None
    for review in reviews:
        author = review.get("user") or {}
        if author.get("id") == reviewer_id and review["state"] != "PENDING":
            latest = review
    if not latest or latest["state"] != "APPROVED" or latest.get("commit_id") != head:
        return None
    require(latest["user"]["type"] == "User" and type(latest["id"]) is int
            and latest["id"] > 0, "Expected a human GitHub review")
    at, ready = map(datetime.fromisoformat, (latest["submitted_at"], ready_at))
    require(at.tzinfo is not None and ready.tzinfo is not None, "Missing review timestamp")
    if not ready < at <= datetime.now(timezone.utc):
        return None
    return dict(review_id=latest["id"], reviewer_id=reviewer_id, head=head, submitted=latest["submitted_at"])

"""Verify an open PR against the tested revision and accept one local human verdict.

Confirm GitHub review readiness before the pre-merge card move. No merges or branch writes.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import board_monitor
import development as dev
import project
import trello_read as reader
import acceptance_checks
from board_connections import ReadError, require
from development_shift import Development, consume, grant_key
from stage_flow import utc
from trello_drill import TrelloDrill, decision_for


def verified_head(policy, state, pr, target, *, verified_release=None):
    root = Path(policy["worktree"]).resolve(strict=True)
    head = dev.git(root, "rev-parse", "HEAD")
    # The PR API can report the original base or the independently checked branch tip.
    actual_base = pr["base"]["sha"]
    if actual_base != policy["base"]:
        require(verified_release is not None and actual_base == verified_release and
                dev.git(root, "merge-base", actual_base, head) == policy["base"],
                "PR base is not the verified documentation update")
    require(pr["state"] == "open" and not pr["merged"] and
            pr["base"]["ref"] == target and
            pr["head"]["repo"]["full_name"] == pr["base"]["repo"]["full_name"] and
            pr["head"]["ref"] == policy["branch"] and pr["head"]["sha"] == head,
            "Expected an open same-repository PR with the approved target and head")
    require(dev.git(root, "branch", "--show-current") == policy["branch"] and
            (root/".git").is_file() and
            Path(dev.git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve() ==
            Path(policy["repository"]).resolve(strict=True)/".git" and
            set(dev.git(root, "diff", "HEAD", "--name-only").splitlines()) == dev.permitted_background(root,policy) and
            not dev.git(root, "diff", "--cached", "--name-only") and
            not dev.git(root, "ls-files", "--others", "--exclude-standard"), "Unexpected checkout changes")
    changed = dev.git(root, "diff", "--name-only", policy["base"], head).splitlines()
    require(changed and set(changed) <= set(policy["files"]) and
            not dev.git(root, "diff", "--summary", policy["base"], head), "Unexpected paths or modes in PR")
    dev.git(root, "merge-base", "--is-ancestor", policy["base"], head)
    source = dev.read_sources(root, policy)
    require(dev.hashes(source) == state["reviewed"]["source"] == state["updated"], "Reviewed files changed")
    return head


def check_decision(plan, sample, gate, target):
    require(plan["ticket"] == sample["ticket"] and plan["sample"] == sample["sample"] and
            plan["receipts"] == sample["receipts"] and plan["feedback"]["revision"] == 1 and
            (plan["status"], plan["current"], plan["target"]) == ("approve", gate, target),
            "Coordinator did not confirm the approved destination")


class Acceptance(Development):
    @property
    def accepts(self):
        return acceptance_checks.of(self.p)

    def inspect(self, args):
        self.allowed()
        require(self.flow.complete and not self.s.get("running") and not self.s.get("pending") and
                not self.s.get("inflight") and self.s.get("reviewed") and "handoff" in self.s["consumed"] and
                self.s["reviewed"]["patch"] == self.s["patch"] and
                self.s["reviewed"]["evidence"] == self.checks.evidence(self.s),
                "Missing or stale handoff")
        self.validate(self.route["gate"])
        entry = self.gate_entry()
        if getattr(self, "pr", None):
            require(self.pr.repo == args.repo, "Unexpected repository")
            pr = self.pr.api("/pulls/" + str(args.number))
        else:
            require("github_review" not in self.s["draft"], "App publication needs the original station")
            raw = subprocess.run(["gh", "api", "repos/"+args.repo+"/pulls/"+str(args.number)],
                                 stdout=subprocess.PIPE, check=True, timeout=25).stdout
            pr = json.loads(raw)
        require(pr["base"]["repo"]["full_name"] == args.repo and pr["number"] == args.number,
                "Unexpected repository or pull request")
        head = verified_head(self.checkout.p, self.s, pr, args.base)
        return dict(pr_action="ready-for-review", pr=pr["html_url"], head=head, base=args.base, patch=self.s["patch"], entry=entry,
                    destination=args.destination, list_id=args.list_id, human=args.human,
                    evidence=self.s["reviewed"]["evidence"], **self.accepts.pack(args.checks))

    def show_gate(self, verdict, phase):
        dest = verdict["destination"]
        snap = self.fetch()
        mapping = {**self.p["lists"], dest: verdict["list_id"]}
        columns = {i["id"]: i["name"] for i in snap["lists"]}
        require(all(columns.get(i) == label and list(columns.values()).count(label) == 1
                    for label, i in mapping.items()), "Changed board route")
        item = next(c for c in snap["cards"] if c["id"] == self.p["card"])
        require(phase in ("waiting", "clarify", "revise", "approve", "accepted"), "Invalid playtest phase")
        stage = dest if phase == "accepted" else self.route["gate"]
        require(item["name"] == self.p["title"] and item["idList"] == mapping[stage], "Unexpected board state")
        sample = self.flow.observe(item["shortLink"], stage)
        sample["feedback"] = dict(revision=1, state=phase, destination=dest, preview=[])
        reader.deliver("mcp", *self.scope, False, dict(snap, simulation=sample))
        return sample, decision_for(sample, self.stop)

    def accept(self, args):
        require(args.destination.casefold() not in {"done", *(x.casefold() for x in self.names)} and
                args.list_id not in self.p["lists"].values() and re.fullmatch("[0-9a-f]{24}", args.list_id) and
                re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", args.repo) and args.number > 0 and
                0 < len(args.human.strip()) <= 100, "Invalid PR or destination")
        self.accepts.complete(self.accepts.pack(args.checks))
        verified = self.inspect(args)
        key = grant_key(self.name, self.p, self.s, "accept", verified)
        if not args.approve:
            print(json.dumps(dict(preview=verified, digest=key, expires=self.p["expires"]), indent=2))
            return
        require(key == args.approve, "Approval does not match current handoff")
        sample, plan = self.show_gate(verified, "approve")
        check_decision(plan, sample, self.route["gate"], args.destination)
        require(self.inspect(args) == verified, "Handoff changed before acceptance")
        from review_ready import ensure_ready
        ensure_ready(self, verified, release=verified.get("release"))
        require(self.inspect(args) == verified, "Feedback or revision changed after GitHub handoff")
        self.s["verdict"] = verified
        consume(self.j, "accept", key, args.approve)
        self.grant = dict(self.p, lists={**self.p["lists"], args.destination: args.list_id})
        TrelloDrill.move(self, args.destination)
        self.validate(args.destination)
        self.s.update(running=None, accepted=utc())
        self.j.save()
        self.show_gate(verified, "accepted")
        print(self.s["accepted"], "Human acceptance confirmed", verified["pr"])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("name")
    for field in ("repo", "base", "destination", "list-id", "human"):
        p.add_argument("--" + field, required=True)
    p.add_argument("--number", type=int, required=True)
    p.add_argument("--check", action="append", default=[], metavar="ID=RESULT",
                   help="passed or waived, once for every acceptance check in the job")
    for field in ("editor", "device"):
        p.add_argument("--" + field, action="append", default=[], choices=acceptance_checks.RESULTS,
                       help="Same as --check " + field + "=RESULT")
    p.add_argument("--approve", help="Digest from local preview after explicit human approval")
    args = p.parse_args()
    require(re.fullmatch("[a-zA-Z0-9_-]+", args.name), "Invalid job")
    with board_monitor.exclusive(project.HOME/"trello-reader") as stop:
        job = Acceptance(args.name, stop)
        args.checks = acceptance_checks.parse(
            args.check + [f"{k}={v}" for k in ("editor", "device") for v in getattr(args, k)], job.accepts)
        job.accept(args)


if __name__ == "__main__":
    try:
        main()
    except ReadError as error:
        sys.exit(str(error))

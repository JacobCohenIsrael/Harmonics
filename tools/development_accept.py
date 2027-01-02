"""Verify an open PR against the tested revision and accept one local human verdict.

Confirm GitHub review readiness before the pre-merge ticket move. No merges or branch writes.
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
import acceptance_checks
from board_connections import ReadError, require
from board_job import BoardJob, decision_for
from development_shift import Development, consume, grant_key
from stage_flow import utc
from ticket_board import field, stage_key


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
    author = None  # The member who must make the acceptance move. Earlier handoffs have none.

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
                    destination=args.destination, human=args.human, **{stage_key(self.p): args.stage_id},
                    evidence=self.s["reviewed"]["evidence"], **self.accepts.pack(args.checks))

    def show_gate(self, verdict, phase):
        dest = verdict["destination"]
        snap = self.fetch()
        mapping = {**self.stages, dest: field(verdict, "stage_id")}
        require(self.mapped(snap, mapping), "Changed board route")
        item = self.find(snap)
        require(phase in ("waiting", "clarify", "revise", "approve", "accepted"), "Invalid playtest phase")
        stage = dest if phase == "accepted" else self.route["gate"]
        require(item and item["title"] == self.p["title"] and item["stage"] == mapping[stage], "Unexpected board state")
        sample = self.flow.observe(item["identifier"], stage)
        sample["feedback"] = dict(revision=1, state=phase, destination=dest, preview=[])
        self.board.deliver(snap, sample)
        return sample, decision_for(sample, self.stop)

    def before_move(self):
        super().before_move()
        # Before acceptance, GitHub calls take a while. The connection's account can change meanwhile.
        require(self.author is None or self.board.member() == self.author, "Board account changed")
        self.requested = True

    def accept(self, args):
        require(args.destination.casefold() not in {"done", *(x.casefold() for x in self.names)} and
                args.stage_id not in self.stages.values() and
                re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", args.repo) and args.number > 0 and
                0 < len(args.human.strip()) <= 100, "Invalid PR or destination")
        self.board.check_id(args.stage_id)
        self.accepts.complete(self.accepts.pack(args.checks))
        verified = self.inspect(args)
        key = grant_key(self.name, self.p, self.s, "accept", verified)
        if not args.approve:
            print(json.dumps(dict(preview=verified, digest=key, expires=self.p["expires"]), indent=2))
            return
        require(key == args.approve, "Approval does not match current handoff")
        self.author = (self.s.get("delivery") or {}).get("author") or self.board.member()
        sample, plan = self.show_gate(verified, "approve")
        check_decision(plan, sample, self.route["gate"], args.destination)
        require(self.inspect(args) == verified, "Handoff changed before acceptance")
        from review_ready import ensure_ready
        ensure_ready(self, verified, release=verified.get("release"))
        require(self.inspect(args) == verified, "Feedback or revision changed after GitHub handoff")
        self.s["verdict"] = verified
        consume(self.j, "accept", key, args.approve)
        self.stages = {**self.stages, args.destination: args.stage_id}
        self.requested = False
        try:
            BoardJob.move(self, args.destination)
        except Exception:
            # After the request it may have arrived, whatever the error says. The read below settles it,
            # and nothing sends it again.
            if not self.requested:
                raise
        try:
            self.validate(args.destination)
        except ReadError as error:
            raise ReadError("Acceptance move unconfirmed. Inspect the board before continuing") from error
        self.s.update(running=None, accepted=utc())
        self.j.save()
        self.show_gate(verified, "accepted")
        print(self.s["accepted"], "Human acceptance confirmed", verified["pr"])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("name")
    for name in ("repo", "base", "destination", "human"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--stage-id", "--list-id", required=True, help="Provider ID of the destination stage")
    p.add_argument("--number", type=int, required=True)
    p.add_argument("--check", action="append", default=[], metavar="ID=RESULT",
                   help="passed or waived, once for every acceptance check in the job")
    for name in ("editor", "device"):
        p.add_argument("--" + name, action="append", default=[], choices=acceptance_checks.RESULTS,
                       help="Same as --check " + name + "=RESULT")
    p.add_argument("--approve", help="Digest from local preview after explicit human approval")
    args = p.parse_args()
    require(re.fullmatch("[a-zA-Z0-9_-]+", args.name), "Invalid job")
    with board_monitor.exclusive(project.board_lock()) as stop:
        job = Acceptance(args.name, stop)
        args.checks = acceptance_checks.parse(
            args.check + [f"{k}={v}" for k in ("editor", "device") for v in getattr(args, k)], job.accepts)
        job.accept(args)


if __name__ == "__main__":
    try:
        main()
    except ReadError as error:
        sys.exit(str(error))

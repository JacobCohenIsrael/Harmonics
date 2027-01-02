"""One-card local development host. No inbound listener, board commands or automatic git publication."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import time

import board_monitor
import development as dev
import project
import worker_roles
import project_checks
import trello_read as reader
from board_connections import ReadError, require
from stage_flow import Handoffs, Journal, route_names, utc
from trello_drill import TrelloDrill, decision_for, private_file


def deadline(stamp):
    when = datetime.fromisoformat(stamp)
    require(when.tzinfo is not None, "Missing time zone")
    return (when - datetime.now(timezone.utc)).total_seconds()


def grant_key(name, policy, state, op, inputs):
    """One approval covers one operation of one named job."""
    return dev.digest([name, policy, state["binding"], op, inputs])


def granted(digest, name, policy, state, op, inputs):
    """Check a spent receipt. Receipts from before the job name was included stay valid."""
    return digest in (grant_key(name, policy, state, op, inputs),
                      dev.digest([policy, state["binding"], op, inputs]))


def consume(journal, op, expected, given):
    state = journal.state
    used = state.setdefault("consumed", {})
    require(not state["halted"] and not state.get("running") and op not in used and given == expected,
            "Expired, stale or already consumed approval")
    used[op] = {"digest": expected, "at": utc()}
    state["running"] = op
    journal.save()


class Development(TrelloDrill):
    """One bounded shift. The private job owns paths and instructions. Trello is the status surface."""

    def __init__(self, name, stop):
        self.stop, self.name = stop, name
        self.p = p = private_file("development", name)
        settings, *_ = project.load_project(p["project"])
        self.scope = settings["HARMONICS_TRELLO_BOARD_ID"], settings["HARMONICS_TRELLO_WORKSPACE_ID"]
        require(settings["HARMONICS_TRELLO_CONNECTION"] == "mcp" and
                self.scope == (p["board"], p["workspace"]), "Wrong project or connection")
        self.configure(p, project.HOME / "evidence" / name)

    def configure(self, p, folder):
        self.p = self.grant = p
        self.workers = worker_roles.resolve(p)
        self.route = worker_roles.route_for(p, self.workers)
        self.names = route_names(self.route)
        require(set(self.names) == set(p["lists"]) and len(set(p["lists"].values())) == 5 and
                all(re.fullmatch("[a-f0-9]{24}", i) for i in [p["card"], *p["lists"].values()]),
                "Unexpected development workflow")
        require(0 < datetime.fromisoformat(p["expires"]).timestamp() -
                datetime.fromisoformat(p["issued"]).timestamp() <= 3600, "Invalid shift duration")
        self.checkout = dev.Checkout(p)
        self.folder = folder
        self.checks = project_checks.adapter(folder, p)
        self.folder.mkdir(exist_ok=True, parents=True)
        self.j = Journal(self.folder / "state.json", p)
        self.s = self.j.state
        if self.s.get("release_sync"):
            self.checkout = dev.Checkout(dict(p, base=self.s["release_sync"]["head"]))
        self.flow = Handoffs(self.route, self.j, self.run_worker)
        if len(self.s["reports"]) > 1:
            worker_roles.saved_review(self.s)
        self.allowed()

    def allowed(self):
        require(not self.stop.exists() and not self.s["halted"] and deadline(self.p["issued"]) <= 0 and
                deadline(self.p["expires"]) > 0 and not (self.folder / "revoked").exists(),
                "Shift expired, revoked, halted or stopped")
        require(private_file("development", self.name) == self.p and reader.running_scope() == self.scope,
                "Private job or board scope changed")

    def decision(self, snap, sample):
        reader.deliver("mcp", *self.scope, False, dict(snap, simulation=sample))
        return decision_for(sample, self.stop)

    def observe_board(self):
        self.allowed()
        snap = self.fetch()
        columns = {x["id"]: x["name"] for x in snap["lists"]}
        require(all(columns.get(i) == stage and list(columns.values()).count(stage) == 1
                    for stage, i in self.p["lists"].items()), "Board route changed")
        item = next((x for x in snap["cards"] if x["id"] == self.p["card"]), None)
        require(item and item["name"] == self.p["title"], "Source missing or changed")
        current = columns[item["idList"]]
        sample = self.flow.observe(item["shortLink"], current)
        require(not self.s["halted"], "Unexpected stage or pending move")
        plan = self.decision(snap, sample)
        require(plan["ticket"] == sample["ticket"] and plan["current"] == current and
                plan["receipts"] == sample["receipts"] and plan["sample"] == sample["sample"],
                "Stale coordinator decision")
        return sample, plan

    def validate(self, source):
        card = super().validate(source)
        require(card["complete"] is False, "Source already completed")
        return card

    def transition(self):
        sample, plan = self.observe_board()
        require(plan["status"] == "move", "Coordinator has not requested this move")
        self.flow.apply(sample, plan, self.validate, self.move)
        # No resend on uncertainty. Persist the observed list before another session.
        sample, plan = self.observe_board()
        require(plan["status"] == ("human" if self.flow.complete else "work"), "Handoff not confirmed")
        return sample, plan

    def inputs(self, op, queue=False):
        require(not self.s.get("running") and not self.s.get("inflight"), "Inspect interrupted action locally")
        stage = {"implement": 1, "apply": 2, "review": 2, "handoff": 3}[op]
        require(len(self.flow.events) == stage-1 and not self.s["pending"], "Wrong operation for stage")
        if op == "implement" and queue:
            self.validate(self.names[0])
        else:
            self.validate(self.names[stage])
        inputs = self.checks.baseline()
        if any(step["worker"] == "Auto" for step in self.p["route"]["steps"]):
            inputs["assignments"] = self.workers
        data = self.checkout.baseline() if op in ("implement", "apply") else self.checkout.snapshot()
        inputs["source"] = dev.hashes(data)
        if op == "implement":
            require(not self.s.get("proposal"), "Existing proposal")
            return inputs
        require(all(self.s["original"].get(k) == v for k, v in inputs.items() if k != "source"),
                "Baseline changed")
        inputs["patch"] = self.s["patch"]
        if op == "apply":
            require(inputs["source"] == self.s["original"]["source"], "Baseline changed")
            if "design" in self.p:
                import design_handoff as design
                design.verify(self.p)
                require(dev.digest(design.exact(self.s["proposal"], self.p["design"])) == inputs["patch"],
                        "Design proposal changed")
                return inputs
            updated, diff = dev.propose(data, self.p["files"], self.s["proposal"])
            require(dev.digest(diff) == inputs["patch"] and dev.hashes(updated) == self.s["updated"],
                    "Proposal changed")
        else:
            require(inputs["source"] == self.s["updated"] and self.s.get("applied"), "Unexpected tested revision")
            inputs["evidence"] = self.checks.evidence(self.s)
            if op == "handoff":
                require(self.s.get("reviewed") == inputs and len(self.s["reports"]) == 2, "Review is stale")
        return inputs

    def run_worker(self, index, reports):
        self.allowed()
        require(index == 1 and len(reports) == 1 and self.s["running"] == "review", "Review grant required")
        return self.review_revision(self.names[3])

    def review_revision(self, stage):
        policy = self.checkout.p
        source = self.checkout.snapshot()
        require(dev.hashes(source) == self.s["updated"], "Revision changed before review")
        diff = (self.folder / "change.diff").read_text(encoding="utf-8")
        require(dev.digest(diff) == self.s["patch"], "Patch changed")
        count = self.approved["evidence"]["tests"]["count"]
        if "design" in policy:
            import design_handoff as design
            task = design.review(self, source, diff, count)
        else:
            task = dev.request(policy, source, dict(diff=diff, tests=count))
        meta, answer = self.dispatch("review", task)
        self.validate(stage)
        require(self.s["updated"] == dev.hashes(self.checkout.snapshot()) and
                self.approved["evidence"] == self.checks.evidence(self.s), "Revision changed during review")
        dev.atomic(self.folder/"review.json", json.dumps(answer, indent=2).encode())
        require(answer == {"verdict": "pass", "findings": []}, "Review did not pass. Inspect private findings.")
        self.s["reviewed"] = self.approved
        return dict(meta, result="pass", summary=worker_roles.LABELS[meta["independence"]] +
                    " · " + self.s["patch"][:12])

    def dispatch(self, role, task):
        worker = next(w for w in self.workers if w["role"] == role)
        if role == "review" and "design" in self.p:
            import design_handoff as design
            design.independent(self.p, worker)
        meta, result = self.call(worker, task)
        require(all(meta.get(k) == worker[k] for k in ("actor", "model", "effort")) and meta.get("session"),
                "Session does not match the approved worker")
        if role == "review":
            author = self.s["implementation"]
            require(all(author[k] == self.workers[0][k] for k in ("actor", "model", "effort"))
                    and meta["session"] != author["session"],
                    "Review needs a separate session for the assigned implementation")
            meta = dict(meta, independence=worker_roles.independence(author, meta))
        return dict(meta, role=role), result

    def call(self, worker, task):
        self.allowed()
        remaining = deadline(self.p["expires"])
        require(remaining > 20, "Insufficient time for another worker")
        return dev.session(worker["provider"], worker, task, min(300, remaining-5))

    def propose(self):
        require("design" not in self.p, "Use the design station")
        self.transition()
        self.validate(self.names[2])
        original = self.checkout.baseline()
        require(dev.hashes(original) == self.approved["source"], "Source changed before proposal")
        meta, proposal = self.dispatch("implementation", dev.request(self.p, original))
        self.validate(self.names[2])
        require(self.checkout.baseline() == original, "Source changed during proposal")
        updated, diff = dev.propose(original, self.p["files"], proposal)
        dev.atomic(self.folder/"change.diff", diff.encode())
        self.s.update(proposal=proposal, updated=dev.hashes(updated), original=self.approved,
                      patch=dev.digest(diff), implementation=meta)
        print("Proposed patch", self.s["patch"], self.folder/"change.diff")

    def install(self):
        require("design" not in self.p, "Use the design station")
        original = self.checkout.baseline()
        updated, diff = dev.propose(original, self.p["files"], self.s["proposal"])
        require(dev.digest(diff) == self.approved["patch"] and dev.hashes(updated) == self.s["updated"],
                "Patch changed")
        self.validate(self.names[2])
        self.checkout.apply(original, updated)
        self.s["applied"] = time.time_ns()
        self.checks.applied(self, original, updated)

    def review(self):
        require(len(self.s["reports"]) == 0, "Already sent for review")
        self.s["reports"].append(dict(self.s["implementation"], result="pass",
                                      summary=f"{self.approved['evidence']['tests']['count']} tests passed · " +
                                      self.s["patch"][:12]))
        self.j.save()
        sample, plan = self.transition()
        require(self.flow.apply(sample, plan, self.validate, self.move), "Missing review")
        self.checks.comparison(self.s)

    def move(self, target):
        if target in self.names[3:]:
            require(dev.hashes(self.checkout.snapshot()) == self.s["updated"] and
                    self.checks.evidence(self.s) == self.approved["evidence"], "Stale verification")
        self.send_move(target)

    def send_move(self, target):
        super().move(target)

    def execute(self, op, approval, queue=False):
        require(not queue or (op == "implement" and not approval), "Queue is preview only")
        self.approved = self.inputs(op, queue)
        key = grant_key(self.name, self.p, self.s, op, self.approved)
        if not approval:
            print(json.dumps(dict(operation=op, digest=key, expires=self.p["expires"], workers=self.workers,
                                  independence=worker_roles.independence(*self.workers), verification=dev.project_kind(self.p), inputs=self.approved),
                             indent=2))
            return
        self.allowed()
        consume(self.j, op, key, approval)
        {"implement": self.propose, "apply": self.install, "review": self.review, "handoff": self.transition}[op]()
        self.s["running"] = None
        self.j.save()
        print(utc(), op, "complete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("operation", choices=("implement", "apply", "review", "handoff"))
    parser.add_argument("--approve", help="Single-use digest from local preview")
    parser.add_argument("--queue", action="store_true", help="Preview in the holding list without dispatch")
    parser.add_argument("--watch", action="store_true", help="Wait for the trigger with a single local implementation grant")
    args = parser.parse_args()
    require(re.fullmatch("[a-zA-Z0-9_-]+", args.name), "Invalid job name")
    with board_monitor.exclusive(project.HOME/"trello-reader") as stop:
        shift = Development(args.name, stop)
        if args.watch:
            require(args.operation == "implement" and args.approve and not args.queue, "Implementation grant required")
            while True:
                sample, plan = shift.observe_board()
                if plan["status"] != "waiting":
                    break
                data = shift.inputs("implement", True)
                require(grant_key(shift.name, shift.p, shift.s, "implement", data) == args.approve, "Scope changed")
                board_monitor.wait(stop, 30)
        shift.execute(args.operation, args.approve, args.queue)


if __name__ == "__main__":
    try:
        main()
    except ReadError as error:
        sys.exit(str(error))

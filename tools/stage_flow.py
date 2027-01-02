"""Constrain the coordinator's next transition to one locally approved drill."""
from datetime import datetime, timezone
import hashlib
import json
import os
import secrets

from board_connections import require


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def route_names(route):
    require(set(route) == {"queue", "trigger", "steps", "gate"}, "Unknown workflow fields")
    steps = route["steps"]
    require(isinstance(steps, list) and 1 <= len(steps) <= 8, "Expected 1 to 8 steps")
    require(all(isinstance(s, dict) and set(s) == {"worker", "stage"} for s in steps), "Invalid step")
    names = [route["queue"], route["trigger"], *(s["stage"] for s in steps), route["gate"]]
    for text in names + [s["worker"] for s in steps]:
        require(isinstance(text, str) and text and text.strip() == text and len(text.encode()) <= 120,
                "Invalid workflow label")
    require(len({s.casefold() for s in names}) == len(names), "Ambiguous stages")
    return names


class Journal:
    """Atomic, one-card history. Persist intent before any external side effect."""

    def __init__(self, path, binding):
        self.path = path
        digest = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
        self.state = {"binding": digest, "events": [], "pending": None, "halted": False}
        if path.exists():
            self.state = json.loads(path.read_text(encoding="utf-8"))
            require(self.state["binding"] == digest, "Run scope or workflow changed")

    def save(self):
        temp = self.path.with_suffix(".tmp")
        with temp.open("w", encoding="utf-8") as stream:
            json.dump(self.state, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, self.path)

    def halt(self, reason):
        self.state["halted"] = True
        self.save()
        print("Workflow paused.", reason, flush=True)


class Handoffs:
    def __init__(self, route, journal, worker=None):
        self.worker = worker
        self.route = route
        self.stages = route_names(route)
        self.journal = journal
        self.state = journal.state
        self.events = self.state["events"]
        self.sample = None
        if worker:
            self.state.setdefault("reports", [])
            if self.state.get("inflight"):
                journal.halt("Interrupted CLI session. No automatic restart.")

    @property
    def complete(self):
        return len(self.events) == len(self.stages) - 2

    def observe(self, ticket, current):
        if not self.state["halted"] and not self.complete:
            self.reconcile(current)
        self.sample = secrets.token_hex(16)
        sample = dict(self.route, ticket=ticket, sample=self.sample,
                      receipts=[e["confirmed"] for e in self.events], halted=self.state["halted"])
        if self.worker:
            fields = ("actor", "model", "basis", "effort", "finished", "result", "summary")
            sample["reports"] = [{k: result[k] for k in fields} for result in self.state["reports"]]
        return sample

    def run_step(self, index, actor):
        reports = self.state["reports"]
        require(len(reports) == index and not self.state.get("inflight"), "Unexpected CLI execution")
        self.state["inflight"] = {"actor": actor, "started": utc()}
        self.journal.save()
        print(utc(), actor, "started", flush=True)
        result = self.worker(index, reports)
        require(result["actor"] == actor and result["result"] == "pass", "Unverified worker result")
        reports.append(dict(result, started=self.state["inflight"]["started"]))
        self.state["inflight"] = None
        self.journal.save()
        print(utc(), actor, "passed", flush=True)

    def reconcile(self, current):
        n = len(self.events)
        pending = self.state["pending"]
        if pending:
            if current != self.stages[n + 2] or pending["target"] != current:
                self.journal.halt("Unconfirmed move. Inspect the board before retrying.")
                return
            self.events.append(dict(pending, confirmed=utc()))
            self.state["pending"] = None
            self.journal.save()
            print(utc(), "Confirmed handoff", n + 1, flush=True)
        elif current != self.stages[n + 1] and not (n == 0 and current == self.stages[0]):
            self.journal.halt("Unexpected stage or missing item.")

    def apply(self, sample, decision, validate, move):
        if self.complete or self.state["halted"]:
            return
        n = len(self.events)
        require(self.sample and decision["sample"] == sample["sample"] == self.sample and
                decision["ticket"] == sample["ticket"] and decision["receipts"] == sample["receipts"],
                "Stale coordinator decision")
        self.sample = None
        if decision["status"] == "waiting" and n == 0:
            return
        source, target = self.stages[n + 1:n + 3]
        actor = "Coordinator" if n == 0 else self.route["steps"][n - 1]["worker"]
        if self.worker and n:
            reports = self.state["reports"]
            if decision["status"] == "work":
                require(not self.state["pending"] and decision["target"] is None and
                        decision["current"] == source and decision["actor"] == actor, "Wrong CLI assignment")
                validate(source)
                self.run_step(n - 1, actor)
                return True
            # StageFlow validates the pass field but omits it from the public dashboard.
            public = [{k: v for k, v in report.items() if k != "result"} for report in sample["reports"]]
            require(len(reports) == n and reports[-1]["actor"] == actor and
                    all(report["result"] == "pass" for report in reports) and
                    decision["reports"] == public, "Missing CLI confirmation")
        require(decision["status"] == "move" and not self.state["pending"] and
                (decision["current"], decision["target"], decision["actor"]) == (source, target, actor),
                "Unexpected transition")
        validate(source)
        outcome = "cli_pass" if self.worker else "simulated_pass"
        self.state["pending"] = {"source": source, "target": target, "actor": actor,
                                 "result": "assigned" if n == 0 else outcome, "requested": utc()}
        self.journal.save()
        print(utc(), "Requesting handoff", n + 1, flush=True)
        try:
            move(target)
        except Exception:
            # An interrupted request may already have succeeded. Read back before deciding.
            print("Move response uncertain. No automatic resend.", flush=True)

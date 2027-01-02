"""One explicitly authorized feedback cycle on a completed clock drill."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import re
import sys

import board_monitor
import clock_feedback
import clock_workers
import project
import trello_read as reader
from board_connections import ReadError, TemporaryReadError, codex_apps, require
from stage_flow import Handoffs, Journal, utc
from trello_drill import TrelloDrill, decision_for, private_file

SIGN = "[Harmonics / Coordinator]"
OWNER = re.compile("ari:cloud:trello::user/[a-f0-9]{24}")


def instant(value):
    stamp = datetime.fromisoformat(value)
    require(stamp.tzinfo is not None, "Expected a UTC timestamp")
    return stamp


def comments(card, author, since):
    require(not card.get("commentsHasMore", False), "Too many comments to verify this drill safely")
    return sorted((c for c in card["comments"] if (c.get("author") or {}).get("id") == author
                   and not c["text"].strip().startswith(SIGN) and instant(c["date"]) > instant(since)),
                  key=lambda c: (instant(c["date"]), c["id"]))


def fingerprint(items):
    return hashlib.sha256(json.dumps([(c["id"], c["text"]) for c in items]).encode()).hexdigest()


def preview(display):
    return [{"label": f"{n} ms", "value": clock_workers.render(n, display), "color": color}
            for n, color in zip(clock_workers.SAMPLES, display["colors"], strict=True)]


def initial_state(baseline, start):
    require(not baseline["halted"] and not baseline.get("inflight") and not baseline["pending"] and
            len(baseline["events"]) == 3 and len(baseline["reports"]) == 2 and
            {r["actor"] for r in baseline["reports"]} == set(clock_workers.ACTORS) and
            all(r["result"] == "pass" and r["values"] == [clock_workers.expected(n) for n in clock_workers.SAMPLES]
                for r in baseline["reports"]), "Requires a completed clock drill")
    return dict(events=baseline["events"], reports=baseline["reports"], revision=1, phase="waiting",
                history=[], display=clock_workers.defaults(), since=start, seen=[], actions=[], outbox=None)


class FeedbackDrill(TrelloDrill):
    def __init__(self, name, stop):
        super().__init__(name, stop, True)
        self.permission = p = private_file("grants", name + "-feedback")
        require(set(p) == {"exercise", "card", "baseline", "author", "since", "expires", "issued",
                           "destination", "list_id"} and p["exercise"] == "clock-feedback-v1" and
                p["card"] == self.grant["card"] and p["baseline"] == self.flow.state["binding"] and
                OWNER.fullmatch(p["author"]) and re.fullmatch("[a-f0-9]{24}", p["list_id"]) and
                p["destination"] not in self.grant["lists"] and p["list_id"] not in self.grant["lists"].values(),
                "Invalid feedback permission")
        self.expires = instant(p["expires"])
        require(0 < (self.expires - instant(p["issued"])).total_seconds() <= 3600 and
                (p["since"] == "entry" or
                 instant(self.flow.events[-1]["requested"]) <= instant(p["since"]) <= instant(p["issued"])),
                "Invalid feedback window")
        self.poster = reader.identity()
        self.destination = p["destination"]
        self.gate = self.route["gate"]
        self.j = Journal(project.HOME / "runs" / (p["card"] + "-feedback.json"), p)
        self.s = self.j.state
        if "revision" not in self.s:
            self.s.update(initial_state(self.flow.state, p["since"]))
            self.j.save()
        self.flow = Handoffs(self.route, self.j, self.run_worker)
        if self.s.get("interpreting"):
            self.j.halt("Interrupted interpretation. Inspect the journal.")

    def allowed(self):
        super().allowed()
        require(private_file("grants", self.name + "-feedback") == self.permission and
                instant(self.permission["issued"]) <= datetime.now(timezone.utc), "Feedback grant changed")

    def list_id(self, target):
        return self.permission["list_id"] if target == self.destination else super().list_id(target)

    def timeout(self):
        self.allowed()
        remaining = (self.expires - datetime.now(timezone.utc)).total_seconds()
        require(remaining > 15, "Too little time for another session")
        return min(75, remaining - 5)

    def run_worker(self, index, reports):
        return clock_workers.execute(index, reports, self.timeout(), self.s["display"],
                                     clock_workers.order(self.route["steps"]))

    def interpreter(self):
        """The first assigned worker also classifies feedback."""
        return clock_workers.ACTORS.index(clock_workers.order(self.route["steps"])[0])

    def read_feedback(self):
        card = self.validate(self.gate)
        return card, comments(card, self.permission["author"], self.s["since"])

    def post(self, message):
        with codex_apps("trello.trelloWriteCard", "add_comment") as send:
            self.allowed()
            send({"cardId": self.ari("card", self.grant["card"]), "text": message})

    def queue(self, text):
        number = len(self.s["actions"])
        self.s["outbox"] = {"text": f"{SIGN} r{self.s['revision']}.{number} — {text}", "sent": False}
        self.j.save()

    def flush(self):
        box = self.s["outbox"]
        require(box.get("poster", self.poster) == self.poster, "Feedback posting account changed")
        card, items = self.read_feedback()
        # Reconcile an uncertain post by exact text and author. Never resend a pending write.
        def find():
            return next((c for c in card["comments"] if (c.get("author") or {}).get("id") ==
                         self.poster and c["text"] == box["text"]), None)
        ack = find()
        if not ack:
            require(not box["sent"], "Comment delivery uncertain. Inspect the card.")
            if self.s["phase"] in ("revise", "approve"):
                self.check_verdict(items)
            box.update(sent=True, poster=self.poster)
            self.j.save()
            self.post(box["text"])
            card, items = self.read_feedback()
            ack = find()
            if not ack:
                raise TemporaryReadError("Waiting for posted comment")
        if self.s["phase"] == "present":
            self.s["phase"] = "waiting"
        self.s["outbox"] = None
        self.j.save()
        print(utc(), "Confirmed feedback reply", self.s["revision"], self.s["phase"], flush=True)

    def check_verdict(self, items):
        require(fingerprint(items) == self.s["verdict"] and self.s["actions"][-1]["revision"] == self.s["revision"],
                "Feedback changed during decision. Check the latest comment.")

    def consume(self, items):
        s = self.s
        fresh = [c for c in items if c["id"] not in s["seen"]]
        if not fresh:
            return
        require(len(s["actions"]) < 12, "Interpretation limit reached")
        s["interpreting"] = True
        self.j.save()
        messages = [c["text"].strip() for c in items[-6:]]
        if (len(fresh) > 6 or any(not m or len(m) > 800 for m in messages)):
            result = dict(action="clarify", question="invalid", session=None)
        else:
            result = clock_feedback.interpret(messages, s["display"], s.get("question"), self.timeout(), self.interpreter())
        _, confirmed = self.read_feedback()
        s["interpreting"] = False
        if fingerprint(confirmed) != fingerprint(items):
            self.j.save()
            return
        if result["action"] == "revise" and s["revision"] >= 4:
            result.update(action="clarify", question="limit")
        phase = result["action"]
        s.update(phase=phase, seen=[c["id"] for c in items], verdict=fingerprint(items),
                 question=result.get("question"))
        s["actions"].append(dict(revision=s["revision"], action=phase, at=utc(), session=result["session"],
                                 model=clock_workers.MODELS[self.interpreter()], effort=clock_workers.EFFORT,
                                 comments=[c["id"] for c in fresh]))
        if phase == "clarify":
            self.queue("Thanks for the feedback. " + clock_feedback.QUESTIONS[s["question"]])
        elif phase == "revise":
            s["next"] = result["display"]
            self.queue("Thanks, I’ll update " + describe(s["display"], s["next"]) +
                       " and have both workers check all six samples. You can reply when the card returns to " + self.gate + ".")
        else:
            s["simulated_pr"] = f"SIM-R{s['revision']}"
            self.queue("Playtest approved. Simulated PR " + s["simulated_pr"] +
                       " recorded locally. Moving to " + self.destination + ". No GitHub PR or merge.")

    def bind_entry(self):
        s = self.s
        if s.get("entry", {}).get("revision") == s["revision"]:
            return
        require(len(s["reports"]) == 2 and all(r["result"] == "pass" for r in s["reports"]),
                "Both verified reports are required")
        entry = self.gate_entry()
        since = entry["date"]
        # An explicitly narrower initial permission still limits which comments we may read.
        if s["revision"] == 1 and self.permission["since"] != "entry":
            since = max(since, self.permission["since"], key=instant)
        s.update(entry=dict(entry, revision=s["revision"]), since=since)
        if s["phase"] == "working":
            s.update(seen=[], question=None)
        self.j.save()

    def process_gate(self, current):
        s = self.s
        if s["phase"] == "publishing":
            require(current == self.destination, "Unconfirmed approval move. Inspect the board.")
            s.update(phase="accepted", accepted=utc())
            self.j.save()
            print(utc(), "Confirmed simulated PR handoff", flush=True)
        if s["phase"] == "accepted":
            require(current == self.destination, "Unexpected change after approval")
            return
        require(current == self.gate, "Playtesting card left the gate")
        self.bind_entry()
        if s["phase"] == "working":
            # A tester may already have replied before we polled the new list.
            _, items = self.read_feedback()
            if items:
                self.consume(items)
                if s["outbox"]:
                    self.flush()
                return
            s["phase"] = "present"
            values = s["reports"][-1]["values"]
            self.queue("Revision ready. " + " and ".join(r["actor"] for r in s["reports"]) + " verified " + " · ".join(values) +
                       ". Please check the dashboard and reply here with your verdict for this revision.")
        if s["outbox"]:
            self.flush()
        elif s["phase"] in ("waiting", "clarify"):
            _, items = self.read_feedback()
            self.consume(items)
            if s["outbox"]:
                self.flush()

    def advance(self, sample, plan):
        s, action = self.s, self.s["phase"]
        gate = self.gate
        target = self.route["steps"][0]["stage"] if action == "revise" else self.destination
        require(action in ("revise", "approve") and not s["outbox"] and self.flow.complete and
                plan["sample"] == sample["sample"] and plan["ticket"] == sample["ticket"] and
                plan["feedback"]["revision"] == s["revision"] and plan["receipts"] == sample["receipts"] and
                (plan["status"], plan["current"], plan["target"]) == (action, gate, target),
                "Unexpected feedback decision")
        require(self.gate_entry()["id"] == s["entry"]["id"], "Card left and re-entered the human gate")
        _, items = self.read_feedback()
        self.check_verdict(items)
        if action == "revise":
            require(s["revision"] < 4 and clock_workers.valid(s["next"]), "Revision outside grant")
            s["history"].append({k: s[k] for k in ("revision", "display", "events", "reports", "entry")})
            s.update(phase="working", revision=s["revision"]+1, display=s.pop("next"), events=[], reports=[],
                     pending=dict(source=gate, target=target, result="rework", actor="Coordinator", requested=utc()))
            self.flow = Handoffs(self.route, self.j, self.run_worker)
        else:
            s.update(phase="publishing", requested=utc())
        self.j.save()
        print(utc(), "Requesting", action, "for revision", s["revision"], flush=True)
        try:
            self.move(target)
        except Exception:
            print("Move response uncertain. Verify next snapshot.", flush=True)

    def show(self, snapshot, sample):
        s = self.s
        sample["feedback"] = dict(revision=s["revision"], state=s["phase"], destination=self.destination,
                                  preview=preview(s["display"]) if self.flow.complete else [])
        reader.deliver("mcp", *self.scope, False, dict(snapshot, simulation=sample))

    def publish(self, snapshot):
        columns = {item["id"]: item["name"] for item in snapshot["lists"]}
        item = next((c for c in snapshot["cards"] if c["id"] == self.grant["card"]), None)
        ticket = item["shortLink"] if item else "missing"
        current = columns.get(item["idList"]) if item else None
        sample = self.flow.observe(ticket, current)
        try:
            if self.s["halted"]:
                self.show(snapshot, sample)
                return
            mapping = {**self.grant["lists"], self.destination: self.permission["list_id"]}
            require(item and item["name"] == self.grant["title"] and all(
                columns.get(key) == label and list(columns.values()).count(label) == 1
                for label, key in mapping.items()), "Card or stage changed")
            if self.s["phase"] != "accepted":
                self.allowed()
            if self.flow.complete:
                self.process_gate(current)
            self.show(snapshot, sample)
            if self.flow.complete:
                if self.s["phase"] in ("approve", "revise"):
                    self.advance(sample, decision_for(sample, self.stop))
                return
            require(self.s["phase"] == "working", "Unexpected rework state")
            if self.flow.apply(sample, decision_for(sample, self.stop), self.validate, self.move):
                sample = self.flow.observe(ticket, current)
                self.show(snapshot, sample)
                self.flow.apply(sample, decision_for(sample, self.stop), self.validate, self.move)
        except TemporaryReadError:
            if self.s.get("interpreting") or self.s.get("inflight"):
                self.j.halt("Interrupted session. Check the local journal.")
            raise
        except (ReadError, KeyError, IndexError, TypeError, ValueError) as exc:
            self.j.halt(str(exc) if isinstance(exc, ReadError) else "Invalid feedback or worker response")
            self.show(snapshot, dict(sample, halted=True))


def describe(before, after):
    changes = []
    if before["format"] != after["format"]:
        changes.append("the format to " + after["format"])
    if before["zero"] != after["zero"]:
        changes.append("the expiry label to “" + after["zero"] + "”")
    if before["colors"] != after["colors"]:
        edits = [(n, b) for n, a, b in zip(clock_workers.SAMPLES, before["colors"], after["colors"]) if a != b]
        changes.append("the colors (" + ", ".join(f"{n} ms → {b}" for n, b in edits) + ")")
    return " and ".join(changes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("--live", action="store_true", required=True)
    args = parser.parse_args()
    with board_monitor.exclusive(project.HOME / "trello-reader") as stop:
        drill = FeedbackDrill(args.project, stop)
        board_monitor.watch("mcp", drill.fetch, drill.publish, stop)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        sys.exit(str(exc) if isinstance(exc, ReadError) else "Feedback stopped (" + type(exc).__name__ + ")")

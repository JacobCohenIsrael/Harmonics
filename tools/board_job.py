"""What every job does with its one ticket, whichever board provider holds it."""
from datetime import datetime, timedelta
import http.client
import json
import time

import project
from board_connections import MAX_BYTES, TemporaryReadError, require


def verified_entry(event, source, target, receipt):
    """Match the ticket's latest move to this handoff. Poll confirmation can lag the move by a full cycle."""
    if not event:
        raise TemporaryReadError("Waiting for the handoff in board history")
    start = datetime.fromisoformat(receipt["requested"])
    # The journal records whole seconds. A board can record milliseconds.
    end = datetime.fromisoformat(receipt["confirmed"]) + timedelta(seconds=1)
    at = datetime.fromisoformat(event["date"])
    if at < start:
        raise TemporaryReadError("Waiting for the current handoff in board history")
    require(at < end and (event["source"], event["target"]) == (source, target),
            "Latest move does not match this verified handoff")
    return {"id": event["id"], "date": event["date"]}


def decision_for(sample, stop):
    # Wait for the actual coordinator poll, not a local copy of the planner.
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline and not stop.exists():
        conn = http.client.HTTPConnection("127.0.0.1", 4317, timeout=4)
        try:
            conn.request("GET", "/api/v1/state")
            response = conn.getresponse()
            if response.status == 200:
                state = json.loads(response.read(MAX_BYTES))
                flow = (state.get("board") or {}).get("flow")
                if flow and flow.get("sample") == sample["sample"]:
                    require(state["counts"]["running"] == 0, "Unexpected live worker")
                    require(flow.get("ticket") == sample["ticket"], "Coordinator ticket changed")
                    require(flow.get("status") != "blocked", "Coordinator blocked this workflow")
                    return flow
        finally:
            conn.close()
        time.sleep(1)
    raise TemporaryReadError("No fresh coordinator decision")


def private_file(folder, name):
    path = (project.HOME / folder / (name + ".json")).resolve()
    require(path.parent == (project.HOME / folder).resolve() and project.ROOT not in path.parents,
            "Invalid private file")
    return json.loads(path.read_text(encoding="utf-8-sig"))


class BoardJob:
    """Subclasses set board, grant, ticket, stages, route and flow, and define allowed()."""

    def fetch(self):
        return self.board.snapshot()

    def validate(self, source):
        self.allowed()
        found = self.board.ticket(self.ticket)
        require(found["closed"] is False and found["id"] == self.ticket and
                found["stage"] == self.stage_id(source) and found["title"] == self.grant["title"] and
                found["description"] == self.grant["description"], "Ticket changed before move")
        return found

    def gate_entry(self):
        event = self.flow.events[-1]
        source, target = self.route["steps"][-1]["stage"], self.route["gate"]
        require(self.flow.complete and event["source"] == source and event["target"] == target and
                event["result"] == "cli_pass" and event["actor"] == self.route["steps"][-1]["worker"],
                "Missing verified review handoff")
        self.allowed()
        return verified_entry(self.board.last_move(self.ticket), self.stage_id(source), self.stage_id(target), event)

    def stage_id(self, name):
        return self.stages[name]

    def move(self, target):
        # The permission is checked again between opening the connection and the one write.
        self.board.move(self.ticket, self.stage_id(target), self.before_move)

    def before_move(self):
        """The last check before the one write."""
        self.allowed()

    def find(self, snapshot):
        found = [t for t in snapshot["tickets"] if t["id"] == self.ticket]
        require(len(found) < 2, "Ambiguous source ticket")
        return found[0] if found else None

    def mapped(self, snapshot, stages):
        """Each configured stage must still exist once, under the same name."""
        names = {s["id"]: s["name"] for s in snapshot["stages"]}
        return all(names.get(key) == label and list(names.values()).count(label) == 1
                   for label, key in stages.items())

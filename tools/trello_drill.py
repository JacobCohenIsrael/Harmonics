"""Run one explicitly granted drill. The normal reader never loads grants."""
import argparse
from datetime import datetime, timedelta, timezone
import http.client
import json
import re
import sys
import time

import board_monitor
import clock_workers
import project
import trello_read as reader
from board_connections import MAX_BYTES, ReadError, TemporaryReadError, codex_apps, require
from stage_flow import Handoffs, Journal, route_names


def verified_entry(read, board, card, source, target, receipt):
    """Find this handoff's Trello time. Poll confirmation can lag the move by a full cycle."""
    start = datetime.fromisoformat(receipt["requested"])
    # The journal records whole seconds, Trello records milliseconds.
    end = datetime.fromisoformat(receipt["confirmed"]) + timedelta(seconds=1)
    args = {"boardId": board, "type": ["MOVE_CARD"], "limit": 50}
    for _ in range(5):
        page = read(args)
        for event in page["activities"]:
            if event["card"]["id"] != card:
                continue
            at = datetime.fromisoformat(event["date"])
            if at < start:
                raise TemporaryReadError("Waiting for the current handoff in board history")
            require(at < end and event["listBefore"]["id"] == source and event["listAfter"]["id"] == target,
                    "Latest move does not match this verified handoff")
            return {"id": event["id"], "date": event["date"]}
        if not page["hasMore"]:
            raise TemporaryReadError("Waiting for the handoff in board history")
        require(page.get("nextCursor"), "Missing board history cursor")
        args["cursor"] = page["nextCursor"]
    raise ReadError("Could not locate the verified handoff in recent board history")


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


def config(name, clock=False):
    settings, _, _, _ = project.load_project(name)
    require(settings.get("HARMONICS_TRELLO_CONNECTION") == "mcp", "Drill requires Trello MCP")
    board, workspace = settings["HARMONICS_TRELLO_BOARD_ID"], settings["HARMONICS_TRELLO_WORKSPACE_ID"]
    key = name + "-clock" if clock else name
    route = private_file("workflows", key)
    grant = private_file("grants", key)
    fields = {"board", "workspace", "card", "title", "description", "lists", "expires"}
    if clock:
        fields.add("exercise")
        require(grant.get("exercise") == "clock-v1", "Wrong worker grant")
        clock_workers.order(route["steps"])
    require(set(grant) == fields,
            "Unexpected grant fields")
    require((board, workspace) == (grant["board"], grant["workspace"]), "Grant scope mismatch")
    require(grant["title"].startswith("[DRILL] ") and isinstance(grant["description"], str),
            "Expected an approved drill")
    names = route_names(route)
    ids = grant["lists"]
    require(isinstance(ids, list) and [s["stage"] for s in ids] == names and
            all(set(s) == {"stage", "id"} for s in ids) and len({s["id"] for s in ids}) == len(names), "Unapproved route")
    grant["lists"] = {s["stage"]: s["id"] for s in ids}
    require(all(re.fullmatch("[a-f0-9]{24}", v) for v in [grant["card"], *grant["lists"].values()]), "Invalid grant IDs")
    return route, grant


class TrelloDrill:
    def __init__(self, name, stop, clock=False):
        self.clock = clock
        self.name, self.stop = name, stop
        self.route, self.grant = config(name, clock)
        self.scope = self.grant["board"], self.grant["workspace"]
        self.expires = datetime.fromisoformat(self.grant["expires"])
        require(self.expires.tzinfo is not None, "Expiry must specify UTC offset")
        runs = project.HOME / "runs"
        runs.mkdir(mode=0o700, exist_ok=True)
        journal = Journal(runs / (self.grant["card"] + ".json"), [self.route, self.grant])
        self.flow = Handoffs(self.route, journal, self.run_worker if clock else None)

    def run_worker(self, index, reports):
        self.allowed()
        remaining = (self.expires - datetime.now(timezone.utc)).total_seconds()
        require(remaining > 15, "Insufficient time for a worker")
        return clock_workers.execute(index, reports, timeout=min(75, remaining - 5),
                                     actors=clock_workers.order(self.route["steps"]))

    def ari(self, kind, value):
        return f"ari:cloud:trello::{kind}/workspace/{self.scope[1]}/{value}"

    def allowed(self):
        require(not self.stop.exists() and datetime.now(timezone.utc) < self.expires,
                "Grant expired or monitor stopped")
        require(config(self.name, self.clock) == (self.route, self.grant), "Local configuration changed")
        require(reader.running_scope() == self.scope, "Coordinator scope changed")

    def fetch(self):
        require(reader.running_scope() == self.scope, "Coordinator scope changed")
        return reader.fetch(reader.CONNECTIONS["mcp"], *self.scope)

    def validate(self, source):
        self.allowed()
        with codex_apps("trello.trelloReadCard", "get") as get:
            card = get({"cardIdOrUrl": self.ari("card", self.grant["card"])})
        require(card["closed"] is False and card["id"] == self.ari("card", self.grant["card"]) and
                card["boardId"] == self.ari("board", self.scope[0]) and
                card["listId"] == self.ari("list", self.grant["lists"][source]) and
                card["name"] == self.grant["title"] and card["description"] == self.grant["description"],
                "Card changed before move")
        return card

    def gate_entry(self):
        event = self.flow.events[-1]
        source, target = self.route["steps"][-1]["stage"], self.route["gate"]
        require(self.flow.complete and event["source"] == source and event["target"] == target and
                event["result"] == "cli_pass" and event["actor"] == self.route["steps"][-1]["worker"],
                "Missing verified review handoff")
        self.allowed()
        with codex_apps("trello.trelloReadBoard", "list_activity") as read:
            return verified_entry(read, self.ari("board", self.scope[0]), self.ari("card", self.grant["card"]),
                                  self.ari("list", self.list_id(source)), self.ari("list", self.list_id(target)), event)

    def list_id(self, target):
        return self.grant["lists"][target]

    def move(self, target):
        with codex_apps("trello.trelloWriteCard", "move") as send:
            self.allowed()
            send({"cardId": self.ari("card", self.grant["card"]),
                  "listId": self.ari("list", self.list_id(target))})

    def publish(self, snapshot):
        columns = {item["id"]: item["name"] for item in snapshot["lists"]}
        item = next((c for c in snapshot["cards"] if c["id"] == self.grant["card"]), None)
        if not self.flow.state["halted"] and not self.flow.complete:
            if not item or item["name"] != self.grant["title"] or any(
                    columns.get(key) != label or list(columns.values()).count(label) != 1
                    for label, key in self.grant["lists"].items()):
                self.flow.journal.halt("Card or mapped columns changed.")
            elif datetime.now(timezone.utc) >= self.expires and not self.flow.state["pending"]:
                self.flow.journal.halt("Grant expired.")
        sample = self.flow.observe(item["shortLink"] if item else "missing", columns[item["idList"]] if item else None)
        reader.deliver("mcp", *self.scope, False, dict(snapshot, simulation=sample))
        if self.flow.complete or self.flow.state["halted"]:
            return
        try:
            decision = decision_for(sample, self.stop)
            if self.flow.apply(sample, decision, self.validate, self.move):
                # A verified CLI result still needs a fresh server decision and card check.
                sample = self.flow.observe(item["shortLink"], columns[item["idList"]])
                reader.deliver("mcp", *self.scope, False, dict(snapshot, simulation=sample))
                confirmed = decision_for(sample, self.stop)
                self.flow.apply(sample, confirmed, self.validate, self.move)
        except TemporaryReadError:
            raise
        except (ReadError, KeyError, ValueError, TypeError) as exc:
            self.flow.journal.halt(str(exc) if isinstance(exc, ReadError) else "Invalid card or worker result.")
            reader.deliver("mcp", *self.scope, False, dict(snapshot, simulation=dict(sample, halted=True)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("--live", action="store_true", required=True, help="Permit the exact card moves in the local grant")
    parser.add_argument("--clock", action="store_true", help="Require the real, fixed read-only clock exercise")
    args = parser.parse_args()
    with board_monitor.exclusive(project.HOME / "trello-reader") as stop:
        drill = TrelloDrill(args.project, stop, args.clock)
        board_monitor.watch("mcp", drill.fetch, drill.publish, stop)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        sys.exit(str(error) if isinstance(error, ReadError) else "Drill stopped (" + type(error).__name__ + ")")

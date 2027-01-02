"""Run one explicitly granted drill. The normal reader never loads grants."""
import argparse
from datetime import datetime, timezone
import re
import sys

import board_monitor
import clock_workers
import project
from board_connections import ReadError, TemporaryReadError, require
from board_job import BoardJob, decision_for, private_file
from stage_flow import Handoffs, Journal, route_names
from ticket_board import field


def config(name, clock=False):
    board = project.load_project(name)
    board.needs("snapshot", "ticket", "move")
    key = name + "-clock" if clock else name
    route = private_file("workflows", key)
    grant = private_file("grants", key)
    fields = {"title", "description", "expires"}
    if clock:
        fields.add("exercise")
        require(grant.get("exercise") == "clock-v1", "Wrong worker grant")
        clock_workers.order(route["steps"])
    require(set(grant) in (fields | {"scope", "ticket", "stages"}, fields | {"board", "workspace", "card", "lists"}),
            "Unexpected grant fields")
    require(grant["title"].startswith("[DRILL] ") and isinstance(grant["description"], str),
            "Expected an approved drill")
    names = route_names(route)
    ids = field(grant, "stages")
    require(isinstance(ids, list) and [s["stage"] for s in ids] == names and
            all(set(s) == {"stage", "id"} for s in ids) and len({s["id"] for s in ids}) == len(names), "Unapproved route")
    grant["stages" if "stages" in grant else "lists"] = {s["stage"]: s["id"] for s in ids}
    ticket, _ = board.bind(grant)
    require(re.fullmatch(r"[\w-]{1,100}", ticket), "Ticket ID cannot name a journal")
    return route, grant


class Drill(BoardJob):
    def __init__(self, name, stop, clock=False):
        self.clock = clock
        self.name, self.stop = name, stop
        self.route, self.grant = config(name, clock)
        self.board = project.load_project(name)
        self.ticket, self.stages = self.board.bind(self.grant)
        self.expires = datetime.fromisoformat(self.grant["expires"])
        require(self.expires.tzinfo is not None, "Expiry must specify UTC offset")
        runs = project.HOME / "runs"
        runs.mkdir(mode=0o700, exist_ok=True)
        journal = Journal(runs / (self.ticket + ".json"), [self.route, self.grant])
        self.flow = Handoffs(self.route, journal, self.run_worker if clock else None)

    def run_worker(self, index, reports):
        self.allowed()
        remaining = (self.expires - datetime.now(timezone.utc)).total_seconds()
        require(remaining > 15, "Insufficient time for a worker")
        return clock_workers.execute(index, reports, timeout=min(75, remaining - 5),
                                     actors=clock_workers.order(self.route["steps"]))

    def allowed(self):
        require(not self.stop.exists() and datetime.now(timezone.utc) < self.expires,
                "Grant expired or monitor stopped")
        require(config(self.name, self.clock) == (self.route, self.grant), "Local configuration changed")
        require(self.board.watched(), "Coordinator scope changed")

    def publish(self, snapshot):
        item = self.find(snapshot)
        if not self.flow.state["halted"] and not self.flow.complete:
            if not item or item["title"] != self.grant["title"] or not self.mapped(snapshot, self.stages):
                self.flow.journal.halt("Ticket or mapped stages changed.")
            elif datetime.now(timezone.utc) >= self.expires and not self.flow.state["pending"]:
                self.flow.journal.halt("Grant expired.")
        names = {s["id"]: s["name"] for s in snapshot["stages"]}
        ticket, current = (item["identifier"], names[item["stage"]]) if item else ("missing", None)
        sample = self.flow.observe(ticket, current)
        self.board.deliver(snapshot, sample)
        if self.flow.complete or self.flow.state["halted"]:
            return
        try:
            decision = decision_for(sample, self.stop)
            if self.flow.apply(sample, decision, self.validate, self.move):
                # A verified CLI result still needs a fresh server decision and ticket check.
                sample = self.flow.observe(ticket, current)
                self.board.deliver(snapshot, sample)
                confirmed = decision_for(sample, self.stop)
                self.flow.apply(sample, confirmed, self.validate, self.move)
        except TemporaryReadError:
            raise
        except (ReadError, KeyError, ValueError, TypeError) as exc:
            self.flow.journal.halt(str(exc) if isinstance(exc, ReadError) else "Invalid ticket or worker result.")
            self.board.deliver(snapshot, dict(sample, halted=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("--live", action="store_true", required=True, help="Permit the exact ticket moves in the local grant")
    parser.add_argument("--clock", action="store_true", help="Require the real, fixed read-only clock exercise")
    args = parser.parse_args()
    with board_monitor.exclusive(project.board_lock()) as stop:
        drill = Drill(args.project, stop, args.clock)
        board_monitor.watch(drill.board.connection, drill.fetch, drill.publish, stop)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        sys.exit(str(error) if isinstance(error, ReadError) else "Drill stopped (" + type(error).__name__ + ")")

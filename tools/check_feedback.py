"""Offline integration check. Disposable coordinator, no external credentials or worker calls."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json

import clock_workers as clock
from check_workflow import docker, decide
from feedback_drill import FeedbackDrill, Handoffs, Journal, initial_state, utc
from test_clock_workers import claude, codex
from trello_board import TrelloBoard

AUTHOR = "test-person"


class Exercise(FeedbackDrill):
    def __init__(self, directory, grant, route):
        self.route = route
        self.gate = route["gate"]
        self.destination = "Accepted"
        self.grant = dict(grant, lists={c["stage"]: c["id"] for c in grant["lists"]})
        self.board = TrelloBoard(dict(board_id=grant["board"], workspace_id=grant["workspace"]), "mcp")
        self.ticket, self.stages = self.board.bind(self.grant)
        self.permission = {"list_id": "2"*24, "author": AUTHOR, "since": "entry"}
        self.poster = AUTHOR
        self.entry = {"date": "2025-01-01T00:00:00Z", "id": "first"}
        self.stop = directory / "stop"
        self.j = Journal(directory / "journal.json", self.permission)
        self.s = self.j.state
        actors = clock.order(route["steps"])
        replies = [codex(), claude()] if actors == clock.ACTORS else [claude(None), codex(verdict="pass")]
        with patch.object(clock, "invoke", side_effect=replies):
            reports = [clock.execute(0, [], 1, actors=actors)]
            reports.append(clock.execute(1, reports, 1, actors=actors))
        if "revision" not in self.s:
            baseline = dict(events=[dict(confirmed=utc()) for _ in range(3)], reports=reports, pending=None, halted=False)
            self.s.update(initial_state(baseline, "2025-01-01T00:00:00Z"))
            self.j.save()
        self.flow = Handoffs(route, self.j, self.run_worker)
        self.log = []
        self.moves = []
        self.columns = [{"id": r["id"], "name": r["stage"]} for r in grant["lists"]]
        self.columns.append({"id": self.permission["list_id"], "name": self.destination})
        self.current = self.gate

    def say(self, text, author=AUTHOR):
        n = len(self.log)+1
        self.log.append(dict(id=str(n), date=f"2025-02-01T00:00:{n:02}Z", text=text, author=dict(id=author)))

    def validate(self, source):
        assert self.current == source
        return {"comments": list(reversed(self.log)), "more_comments": False}

    def allowed(self):
        pass

    def timeout(self):
        return 5

    def post(self, message):
        self.say(message, self.poster)

    def gate_entry(self):
        return self.entry

    def move(self, target):
        self.moves.append(target)
        self.current = target
        if target == self.gate:
            self.entry = {"date": f"2025-02-01T00:00:{len(self.log):02}.500Z", "id": "revised"}

    def poll(self):
        ticket = dict(id=self.ticket, identifier="Test0001", title=self.grant["title"], stage=self.stage_id(self.current))
        self.publish(dict(name="Demo", id=self.grant["board"], stages=self.columns, tickets=[ticket], captured_at=utc()))
        assert not self.s["halted"], self.s["phase"]


def fixture(directory, actors=clock.ACTORS):
    examples = Path(__file__).resolve().parent.parent / "examples"
    route = json.loads((examples / "workflow.example.json").read_text())
    grant = json.loads((examples / "grant.example.json").read_text())
    for step, actor in zip(route["steps"], actors, strict=True):
        step["worker"] = actor
    return Exercise(directory, grant, route)


def rehearse(actors):
    with TemporaryDirectory() as temp:
        run = fixture(Path(temp), actors)
        container = docker("run", "--rm", "-d", "--network", "none", "--read-only", "--cap-drop", "ALL",
                           "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777",
                           "-e", "HARMONICS_TRELLO_BOARD_ID=" + run.grant["board"],
                           "harmonics:local", "/app/WORKFLOW.trello.md")
        display = dict(clock.defaults(), format="M:SS", zero="End!")
        display["colors"][-1] = "#FF0000"
        interpretations = [dict(action="clarify", session=None, question="color"),
                           dict(action="revise", session=None, display=display),
                           dict(action="approve", session=None)]
        answers = [clock.render(ms, display) for ms in clock.SAMPLES]
        values = dict(values=answers, colors=display["colors"])
        def invoke(index, prompt, timeout):
            reviewing = clock.ACTORS[index] == actors[1]
            answer = json.dumps(dict(values, verdict="pass") if reviewing else values)
            if index:
                return json.dumps(dict(json.loads(claude()), result=answer))
            lines = codex().splitlines()
            data = json.loads(lines[2])
            data["item"]["text"] = answer
            lines[2] = json.dumps(data)
            return "\n".join(lines)

        plans = []
        def deliver(*args):
            plan = decide(container, args[-1])
            plans.append(plan)
            print(run.current, plan["status"], flush=True)
            assert plan["status"] != "blocked"
        try:
            with (patch("trello_board.reader.deliver", side_effect=deliver),
                  patch("feedback_drill.decision_for", side_effect=lambda *_: plans[-1]),
                  patch("feedback_drill.clock_feedback.interpret", side_effect=interpretations) as classify,
                  patch.object(clock, "invoke", side_effect=invoke) as jobs):
                run.say("Different color please")
                run.poll()
                assert plans[-1]["status"] == "clarify" and not run.moves
                run.say("Red for expiry, End! and unpadded minutes")
                run.poll()
                run.say("Approved before review")
                run.poll()
                run.poll()
                assert run.current == run.gate and classify.call_count == 2
                run.say("Looks good now")
                run.poll()
                assert classify.call_args.args[0] == ["Looks good now"]
                assert classify.call_args.args[-1] == clock.ACTORS.index(actors[0])
                assert tuple(r["actor"] for r in run.s["reports"]) == actors
                assert run.s["revision"] == 2 and run.s["phase"] == "publishing"
                assert plans[-1]["feedback"]["preview"][-1]["color"] == "#FF0000"
                run.poll()
                assert plans[-1]["status"] == "accepted" and jobs.call_count == 2
                assert run.moves == ["Draft", "Proof", "Signoff", "Accepted"]
                print(" then ".join(actors), "verified clarification, rework, independent review, fresh approval and simulated PR.")
        finally:
            docker("stop", "-t", "3", container)


def main():
    for actors in (clock.ACTORS, clock.ACTORS[::-1]):
        rehearse(actors)


if __name__ == "__main__":
    main()

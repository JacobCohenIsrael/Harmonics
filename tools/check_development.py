"""Opt-in live CLIs on a synthetic board and disposable Python repository."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from board_connections import require
from check_workflow import decide, docker
import development as dev
from development_shift import Development, deadline, grant_key
import project
from stage_flow import utc
from trello_board import TrelloBoard
import worker_roles


SOURCE = '''def page_count(items, per_page):
    """Number of pages needed for nonnegative items and a positive page size."""
    return items // per_page
'''
CASES = [(0, 8), (1, 8), (7, 8), (8, 8), (9, 8), (16, 8), (17, 8), (10**20 + 1, 10)]


def profile(name, value):
    provider, _, model = value.partition(":")
    return dict(name=name, provider=provider, model=model, effort="medium")


def example(root, image, implement, review):
    repo, tree = root/"repo", root/"task"
    repo.mkdir()
    dev.git(repo, "init", "-q", "-b", "main")
    dev.git(repo, "config", "core.hooksPath", ".empty-hooks")
    (repo/"pages.py").write_text(SOURCE, encoding="utf8")
    dev.git(repo, "add", "pages.py")
    dev.git(repo, "-c", "commit.gpgsign=false", "-c", "user.name=Fixture",
            "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Example")
    dev.git(repo, "worktree", "add", "-q", "-b", "fix-pagination", str(tree))
    route = dict(queue="Backlog", trigger="Ready", gate="Human verification",
                 steps=[dict(stage="Implementation", worker="implementer"), dict(stage="Review", worker="reviewer")])
    names = ["Backlog", "Ready", "Implementation", "Review", "Human verification"]
    now = datetime.now(timezone.utc)
    return dict(title="Count the final partial page", card="c"*24, board="a"*24, workspace="b"*24,
                lists={name: str(i)*24 for i, name in enumerate(names)}, route=route,
                issued=now.isoformat(), expires=(now+timedelta(minutes=15)).isoformat(),
                repository=str(repo), worktree=str(tree), branch="fix-pagination",
                base=dev.git(tree, "rev-parse", "HEAD"), files=["pages.py"], context=[],
                brief="Fix page_count for partial pages, exact multiples, zero and arbitrarily large "
                      "nonnegative integers. Assume positive integer page size. Change only the return "
                      "expression, using integer math. No tests, imports or other edits.",
                acceptance=[dict(id="pages", label="Page count", words=["page count"])],
                profiles=[profile("implementer", implement), profile("reviewer", review)],
                verification=dict(kind="python-cases", image=image, function="page_count",
                                  cases=[dict(args=[n, d], expected=(n+d-1)//d) for n, d in CASES]))


class Demo(Development):
    """Only the tracker is a fixture. The coordinator, workers and checks are real."""

    def __init__(self, policy, folder, container):
        self.current, self.container = "Ready", container
        self.binding = dev.digest(policy)
        self.name = folder.name
        self.board = TrelloBoard(dict(board_id=policy["board"], workspace_id=policy["workspace"]), "mcp")
        self.configure(policy, folder)

    def allowed(self):
        require(dev.digest(self.p) == self.binding and not self.s["halted"] and
                deadline(self.p["expires"]) > 0 and not (self.folder/"revoked").exists(),
                "Example authorization expired or changed")

    def validate(self, source):
        self.allowed()
        require(self.current == source, "Example stage changed")

    def fetch(self):
        p = self.p
        return dict(name="Example", id=p["board"], captured_at=utc(),
                    stages=[dict(name=k, id=v) for k, v in self.stages.items()],
                    tickets=[dict(id=self.ticket, identifier="Demo0001", title=p["title"],
                                  stage=self.stages[self.current])])

    def decision(self, snap, sample):
        plan = decide(self.container, self.board.payload(snap, sample))
        print(plan["current"], plan["status"], plan.get("actor"), flush=True)
        return plan

    def send_move(self, target):
        self.allowed()
        self.current = target

    def run(self):
        print(self.workers[0]["model"], "implements,", self.workers[1]["model"], "reviews ·",
              worker_roles.independence(*self.workers), flush=True)
        for op in ("implement", "apply", "review", "handoff"):
            # This one-shot drill permits these operations only in its generated fixture.
            key = grant_key(self.name, self.p, self.s, op, self.inputs(op))
            self.execute(op, key)
        require(self.flow.complete and self.current == self.route["gate"] and
                all(r["result"] == "pass" for r in self.s["reports"]), "Incomplete handoff")
        receipt = dict(workers=self.s["reports"], handoffs=self.s["events"], stage=self.current,
                       evidence=self.checks.evidence(self.s), patch=self.s["patch"])
        dev.atomic(self.folder/"result.json", json.dumps(receipt, indent=2).encode())
        print("Verified independent review and human handoff.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True, help="Use the signed-in CLIs on the fixture")
    for role in ("implement", "review"):
        parser.add_argument("--"+role, required=True, metavar="PROVIDER:MODEL",
                            help="claude or codex, then the exact model ID. The two models must differ")
    args = parser.parse_args()
    worker_roles.independence(*(dict(profile(r, v), actor=v.partition(":")[0])
                                for r, v in (("implementer", args.implement), ("reviewer", args.review))))
    folder = project.HOME/"evidence"/("python-demo-"+uuid4().hex[:12])
    print("Evidence", folder, flush=True)
    image = docker("image", "inspect", "--format", "{{.Id}}", "python:3.13-slim")
    with TemporaryDirectory(prefix="harmonics-python-") as temp:
        policy = example(Path(temp).resolve(), image, args.implement, args.review)
        cid = docker("run", "--rm", "-d", "--network", "none", "--read-only", "--cap-drop", "ALL",
                     "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777",
                     "-e", "HARMONICS_TRELLO_BOARD_ID="+policy["board"],
                     "harmonics:local", "/app/WORKFLOW.trello.md")
        try:
            Demo(policy, folder, cid).run()
        finally:
            docker("stop", "-t", "3", cid)


if __name__ == "__main__":
    main()

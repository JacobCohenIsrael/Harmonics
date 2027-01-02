"""Jobs on the board contract: what is validated first, sent once and read back."""
from contextlib import nullcontext
import json
from pathlib import Path
import queue
import tempfile
from types import SimpleNamespace
from unittest import TestCase, mock

import board_connections
from board_connections import ReadError, TemporaryReadError
from board_fixture import LINK, MEMBER, Service, TransitionBoard, status
import design_station
import development_accept
import merge_monitor
import playtest_handoff
import playtest_monitor
import project
import standalone
import trello_board
from trello_board import TrelloBoard


class Design(TestCase):
    def test_study_check_reads_its_sources_and_ticket(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.object(project, "HOME", home))
        service = Service(stage="Ready")
        study = object.__new__(design_station.Study)
        study.name, study.folder = "study", home/"evidence"
        study.p = dict(project="demo", scope=dict(site="tickets.example.org", plan="PLAN"), ticket="PLAN-7",
                       stage_id=status("Ready"), title="Title", description="Details", url=LINK, files={"a.txt": "digest"})
        (home/"designs").mkdir()
        (home/"designs"/"study.json").write_text(json.dumps(study.p))
        self.enterContext(mock.patch.object(project, "load_project", return_value=TransitionBoard(service)))
        files = self.enterContext(mock.patch.object(design_station, "source", return_value={"a.txt": "digest"}))
        study.check()
        study.check(board=False)
        service.ticket["summary"] = "Changed"
        with self.assertRaisesRegex(ReadError, "Task changed"):
            study.check()
        files.return_value = {"a.txt": "other"}
        with self.assertRaisesRegex(ReadError, "Scope changed"):
            study.check()


class Trello(TestCase):
    def test_ticket_without_its_comments_stops(self):
        board = TrelloBoard(dict(board_id="a"*24, workspace_id="b"*24), "mcp")
        card = dict(id=board.ari("card", "c"*24), boardId=board.ari("board", "a"*24), listId=board.ari("list", "d"*24),
                    name="Title", description="", closed=False, comments=[])
        for change in (dict(comments=None), None):
            reply = {k: v for k, v in card.items() if k != "comments"} if change is None else dict(card, **change)
            with mock.patch.dict(trello_board.CHANNELS, mcp=lambda *_: nullcontext(lambda args: reply)):
                with self.assertRaisesRegex(ReadError, "without its comments"):
                    board.ticket("c"*24)
        with mock.patch.dict(trello_board.CHANNELS, mcp=lambda *_: nullcontext(lambda args: card)):
            self.assertEqual(board.ticket("c"*24)["comments"], [])

    def test_codex_timeout_is_a_lost_response(self):
        process = mock.Mock(stdout=mock.MagicMock())
        with (mock.patch.object(board_connections.shutil, "which", return_value="codex"),
              mock.patch.object(board_connections.subprocess, "Popen", return_value=process),
              mock.patch.object(board_connections.queue, "Queue", return_value=mock.Mock(get=mock.Mock(side_effect=queue.Empty)))):
            with self.assertRaises(TemporaryReadError), board_connections.codex_apps("fixture.list", "list"):
                pass


class Preflight(TestCase):
    def test_tester_is_validated_before_anything_starts(self):
        job = dict(title="T", description="D", branch="b", base="a"*40, worktree="w", files=[], context=[], brief="", project="demo",
                   scope=dict(site="tickets.example.org", plan="PLAN"), ticket="PLAN-7",
                   stages={n: status(n) for n in ("Backlog", "Ready", "Develop", "Review", "Test")},
                   route=dict(queue="Backlog", trigger="Ready", gate="Test",
                              steps=[dict(stage="Develop", worker="Codex CLI"), dict(stage="Review", worker="Claude CLI")]),
                   codex=dict(model="model-a", effort="low"), claude=dict(model="model-b", effort="low"),
                   acceptance=[dict(id="browser", label="Browser", words=["browser"])])
        info = dict(job=job, ticket_url=LINK, stage_id=status("Ready to Merge"), destination="Ready to Merge", board_name="Plan",
                    repo="org/game", base_branch="main", human="Person", station="Local")
        self.enterContext(mock.patch.object(project, "load_project", return_value=TransitionBoard(Service())))
        self.enterContext(mock.patch.object(standalone.project_checks, "adapter"))
        standalone.scope(info)
        standalone.scope(dict(info, tester="person:18"))
        standalone.scope(dict(info, tester_ari="person:18"))
        for extra in (dict(tester="someone"), dict(tester_ari="someone"), dict(tester=None),
                      dict(tester="person:18", tester_ari="person:18")):
            with self.subTest(extra=extra), self.assertRaises(ReadError):
                standalone.scope(dict(info, **extra))


class Readback(TestCase):
    def test_done_needs_exactly_one_source_ticket(self):
        job = object.__new__(merge_monitor.MergeMonitor)
        board = TransitionBoard(Service(stage="Ready to Merge"))
        snap = board.snapshot()
        job.ticket, job.stages = "PLAN-7", {"Ready to Merge": status("Ready to Merge"), "Done": status("Done")}
        job.verdict, job.bound = dict(destination="Ready to Merge"), dict(card=LINK)
        job.fetch, job.validate = mock.Mock(return_value=snap), mock.Mock(return_value=dict(url=LINK))
        self.assertEqual(job.board_stage(), "Ready to Merge")
        for tickets in ([], snap["tickets"]*2):
            job.fetch.return_value = dict(snap, tickets=tickets)
            with self.assertRaisesRegex(ReadError, "[Aa]mbiguous source ticket"):
                job.board_stage()

    def test_comments_are_ordered_by_time_across_offsets(self):
        job = SimpleNamespace(s=dict(delivery=dict(id="note", date="2027-01-01T10:00:00Z", tester=MEMBER)))
        def comment(name, date):
            return dict(id=name, date=date, text="Comment", author=dict(id=MEMBER))
        rows = [comment("second", "2027-01-01T11:30:00Z"), comment("first", "2027-01-01T13:00:00+02:00"),
                comment("before", "2027-01-01T11:59:00+02:00"), comment("third", "2027-01-01T06:31:00-05:00")]
        with mock.patch.object(playtest_handoff, "confirm"):
            found = playtest_handoff.eligible(job, dict(date="2027-01-01T10:00:00Z"), dict(comments=rows))
        self.assertEqual([c["id"] for c in found], ["first", "second", "third"])

    def acceptance(self, lose, arrives=True, failure=None, member=None, author=None):
        """The real acceptance move on the synthetic provider."""
        service = Service(stage="Test")
        job = object.__new__(development_accept.Acceptance)
        job.board, job.ticket, job.name = TransitionBoard(service), "PLAN-7", "job"
        job.stages = {"Test": status("Test")}
        job.p = job.grant = dict(ticket="PLAN-7", title="Title", description="Details",
                                 acceptance=[dict(id="browser", label="Browser", words=["browser"])])
        job.names, job.route = ["Test"], dict(gate="Test")
        job.s = dict(binding="b", halted=False, patch="p", reviewed={})
        job.j = mock.Mock(state=job.s)
        job.allowed = mock.Mock()
        job.inspect = mock.Mock(return_value=dict(pr="pr", destination="Ready to Merge"))
        sample = dict(sample="s", ticket="PLAN-7", receipts=[1, 2, 3])
        job.show_gate = mock.Mock(return_value=(sample, sample))
        if author:
            job.s["delivery"] = dict(author=author)
        if lose:
            service.lose.add("transition")
        if failure:
            real = service.write
            def fails(kind, value):
                real(kind, value)
                raise failure
            service.write = fails
        if not arrives:
            def lost(kind, value):
                service.sent.append((kind, value))
                raise TemporaryReadError("Response lost")
            service.write = lost
        args = SimpleNamespace(destination="Ready to Merge", stage_id=status("Ready to Merge"), repo="org/game", number=1,
                               human="Person", checks=dict(browser="passed"))
        args.approve = development_accept.grant_key(job.name, job.p, job.s, "accept", job.inspect.return_value)
        with mock.patch.object(development_accept, "check_decision"), mock.patch("review_ready.ensure_ready") as github:
            if member:
                github.side_effect = lambda *a, **k: setattr(job.board, "member", lambda: member)
            try:
                job.accept(args)
            except ReadError as error:
                return job, service, error
        return job, service, None

    def test_lost_acceptance_response_is_settled_by_one_read(self):
        job, service, error = self.acceptance(lose=True)
        self.assertIsNone(error)
        self.assertTrue(job.s["accepted"])
        self.assertIsNone(job.s["running"])
        self.assertEqual(service.sent, [("transition", "go-ready-to-merge")])

    def test_any_failure_after_the_acceptance_request_is_read_back(self):
        for failure in (ReadError("Board read failed"), ConnectionResetError(), KeyError("content")):
            with self.subTest(failure=failure):
                job, service, error = self.acceptance(lose=False, failure=failure)
                self.assertIsNone(error)
                self.assertTrue(job.s["accepted"])
                self.assertEqual(len(service.sent), 1)

    def test_acceptance_move_needs_the_same_member_after_the_github_calls(self):
        for change in (dict(member="person:18"), dict(author="person:18")):
            with self.subTest(change=change):
                job, service, error = self.acceptance(lose=False, **change)
                self.assertRegex(str(error), "account changed")
                self.assertEqual(service.sent, [])
                self.assertNotIn("accepted", job.s)
        self.assertIsNone(self.acceptance(lose=False, author=MEMBER)[2])

    def test_member_is_checked_last_before_the_move(self):
        job, calls = object.__new__(development_accept.Acceptance), []
        job.author = MEMBER
        job.allowed = lambda: calls.append("allowed")
        job.board = mock.Mock(member=lambda: calls.append("member") or MEMBER)
        job.before_move()
        self.assertEqual(calls, ["allowed", "member"])

    def test_unconfirmed_acceptance_move_stays_open_for_inspection(self):
        job, service, error = self.acceptance(lose=False, arrives=False)
        self.assertRegex(str(error), "unconfirmed.*Inspect")
        self.assertNotIsInstance(error, TemporaryReadError)
        self.assertEqual(job.s["running"], "accept")
        self.assertNotIn("accepted", job.s)
        self.assertEqual(len(service.sent), 1)

    def test_signed_in_member_is_checked_before_each_write(self):
        job = object.__new__(playtest_monitor.Monitor)
        job.board = mock.Mock(**{"member.return_value": "person:17"})
        job.note, job.entry, job.release, job.receipt = dict(author="person:17"), dict(id="e"), "r", {}
        job.s, job.armed, job.log, job.record = {}, True, mock.Mock(), {}
        job.gate_entry, job.release_head = mock.Mock(return_value=job.entry), mock.Mock(return_value="r")
        job.read = mock.Mock(return_value=(dict(comments=[]), []))
        with mock.patch.object(playtest_handoff, "verify_draft"), mock.patch.object(playtest_handoff, "post") as post:
            job.pinned([])
            job.board.member.return_value = "person:18"
            with self.assertRaisesRegex(ReadError, "account changed"):
                job.pinned([])
            decision = dict(action="clarify", text="Question")
            with self.assertRaisesRegex(ReadError, "account changed"):
                job.acknowledge(dict(comments=[]), decision)
            post.assert_not_called()
            self.assertNotIn("attempted", decision)

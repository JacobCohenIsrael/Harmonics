import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

import clock_feedback as language
import clock_workers as clock
from board_connections import ReadError, TemporaryReadError
from board_job import verified_entry
from trello_board import TrelloBoard
from check_feedback import fixture, AUTHOR
from feedback_drill import comments, preview
from test_clock_workers import claude, codex


class FeedbackTest(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.runbook = fixture(self.path)
        self.enterContext(mock.patch("builtins.print"))
        self.enterContext(mock.patch("trello_board.reader.deliver"))
        self.ask = self.enterContext(mock.patch.object(language, "interpret"))

    def test_wrong_author_and_own_comments_cannot_approve(self):
        r = self.runbook
        r.say("approved", "another")
        r.say("[Harmonics / Coordinator] approved")
        r.poll()
        self.ask.assert_not_called()
        self.assertFalse(r.moves)

    def test_clarification_is_recoverable_and_only_once(self):
        self.ask.return_value = dict(action="clarify", question="format", session=None)
        r = self.runbook
        r.say("Change it")
        r.poll()
        other = fixture(self.path)
        other.log = r.log
        other.poll()
        self.ask.assert_called_once()
        self.assertEqual(len(other.log), 2)
        self.assertEqual(other.s["phase"], "clarify")

    def test_tester_cannot_impersonate_the_separate_posting_account(self):
        r = self.runbook
        r.poster = "coordinator"
        r.queue("Please clarify")
        r.say(r.s["outbox"]["text"])
        r.flush()
        self.assertIsNone(r.s["outbox"])
        self.assertEqual([c["author"]["id"] for c in r.log], [AUTHOR, r.poster])
        r.say("Approved", r.poster)
        self.assertEqual(r.read_feedback()[1], [])

    def test_uncertain_post_never_duplicates(self):
        r = self.runbook
        self.ask.return_value = dict(action="clarify", question="zero", session=None)
        r.say("Please change the label")
        with mock.patch.object(r, "post", side_effect=OSError):
            with self.assertRaises(OSError):
                r.poll()
        other = fixture(self.path)
        other.log = r.log
        with self.assertRaises(ReadError):
            other.flush()
        self.assertEqual(len(other.log), 1)
        other.say(other.s["outbox"]["text"])
        other.flush()
        self.assertIsNone(other.s["outbox"])

    def test_changed_or_retracted_approval_blocks(self):
        r = self.runbook
        r.say("I approve")
        self.ask.return_value = dict(action="approve", session=None)
        r.consume(r.log)
        r.log[0]["text"] = "Wait!"
        with self.assertRaises(ReadError):
            r.flush()
        self.assertFalse(r.moves)

    def test_stale_verdict_cannot_cross_revision(self):
        r = self.runbook
        r.say("I approve")
        self.ask.return_value = dict(action="approve", session=None)
        r.consume(r.log)
        r.s["revision"] += 1
        with self.assertRaises(ReadError):
            r.check_verdict(r.log)

    def test_comments_during_rework_are_excluded(self):
        r = self.runbook
        r.say("Pass")
        self.assertFalse(comments(r.validate(r.gate), AUTHOR, r.log[-1]["date"]))
        with self.assertRaises(ReadError):
            comments(dict(more_comments=True, comments=[]), AUTHOR, r.s["since"])

    def test_revision_cap(self):
        r = self.runbook
        r.s["revision"] = 4
        self.ask.return_value = dict(action="revise", session=None, display=clock.defaults())
        r.say("change it")
        r.poll()
        self.assertEqual(r.s["question"], "limit")
        self.assertFalse(r.moves)

    def test_comments_arriving_during_interpretation_defer_the_decision(self):
        r = self.runbook
        r.say("I approve")
        self.ask.side_effect = lambda *_: r.say("actually no")
        r.poll()
        self.assertFalse(r.moves)
        self.assertFalse(r.s["actions"])


    def test_first_revision_honors_a_narrower_grant(self):
        r = self.runbook
        r.say("Already approved")
        r.permission["since"] = r.log[-1]["date"]
        r.poll()
        self.ask.assert_not_called()

    def test_notification_does_not_discard_feedback_during_post_or_on_restart(self):
        r = self.runbook
        r.s.update(phase="working", revision=2)
        def race(message):
            r.say("Looks great")
            r.say(message)
        with mock.patch.object(r, "post", side_effect=race):
            r.poll()
        other = fixture(self.path)
        other.log = r.log
        self.ask.return_value = dict(action="clarify", question="approval", session=None)
        other.poll()
        self.assertEqual(self.ask.call_args.args[0], ["Looks great"])
        self.assertEqual(other.s["since"], r.entry["date"])

    def test_new_gate_entry_invalidates_previous_approval(self):
        r = self.runbook
        r.say("I approve")
        self.ask.return_value = dict(action="approve", session=None)
        r.process_gate(r.gate)
        r.entry = {"id": "later", "date": "2025-03-01T01:00:01Z"}
        sample = r.flow.observe("test", r.gate)
        plan = dict(sample, target=r.destination, current=r.gate, status="approve", feedback={"revision": 1})
        with self.assertRaisesRegex(ReadError, "re-entered"):
            r.advance(sample, plan)
        self.assertFalse(r.moves)

    def test_only_post_move_feedback_reaches_interpreter_before_announcement(self):
        r = self.runbook
        r.s.update(phase="working", revision=2)
        r.say("Approve previous")
        r.say("Tied timestamp")
        r.entry = {"id": "second", "date": r.log[-1]["date"]}
        r.say("Approve current")
        r.log[-1]["date"] = "2025-02-01T00:00:02.001Z"
        self.ask.return_value = dict(action="approve", session=None)
        r.process_gate(r.gate)
        self.assertEqual(self.ask.call_args.args[0], ["Approve current"])
        self.assertEqual(r.s["phase"], "approve")
        self.assertEqual(len(r.log), 4)
        self.assertNotIn("Revision ready", r.log[-1]["text"])

    def test_approval_after_move_before_confirmation_and_notification(self):
        r = self.runbook
        r.s.update(phase="working", revision=2)
        r.entry = {"id": "second", "date": "2025-02-01T00:00:01.680Z"}
        r.say("Request a change")
        r.say("Looks great, I approve")
        r.log[-1]["date"] = "2025-02-01T00:00:16.056Z"
        self.ask.return_value = dict(action="approve", session=None)
        r.process_gate(r.gate)
        self.assertEqual(self.ask.call_args.args[0], ["Looks great, I approve"])
        self.assertEqual(r.s["actions"][-1]["revision"], 2)
        self.assertEqual(r.s["simulated_pr"], "SIM-R2")


class MoveHistoryTest(TestCase):
    receipt = {"requested": "2025-02-01T00:00:01Z", "confirmed": "2025-02-01T00:00:34Z"}
    board = TrelloBoard(dict(board_id="a"*24, workspace_id="b"*24), "mcp")
    action = dict(card={"id": board.ari("card", "c"*24)}, id="move", date="2025-02-01T00:00:01.680Z",
                  listBefore={"id": board.ari("list", "d"*24)}, listAfter={"id": board.ari("list", "e"*24)})

    def lookup(self, read):
        with mock.patch("trello_board.codex_apps") as apps:
            apps.return_value.__enter__.return_value = read
            event = self.board.last_move("c"*24)
            apps.assert_called_once_with("trello.trelloReadBoard", "list_activity")
        return verified_entry(event, "d"*24, "e"*24, self.receipt)

    def test_paginates_filtered_history_and_preserves_milliseconds(self):
        read = mock.Mock(side_effect=[
            dict(activities=[dict(self.action, card={"id": "other"})], hasMore=True, nextCursor="next"),
            dict(activities=[self.action], hasMore=False)])
        self.assertEqual(self.lookup(read), {"id": "move", "date": self.action["date"]})
        self.assertEqual(read.call_args.args[0]["cursor"], "next")
        self.assertEqual(read.call_args.args[0]["type"], ["MOVE_CARD"])

    def test_never_falls_back_to_stale_or_wrong_move(self):
        for events in [[], [dict(self.action, date="2025-01-01T00:00:00Z")]]:
            with self.assertRaises(TemporaryReadError):
                self.lookup(lambda _: dict(activities=events, hasMore=False))
        for change in [dict(listBefore={"id": self.board.ari("list", "f"*24)}), dict(listAfter={"id": "wrong"}),
                       dict(date="2025-02-01T00:00:35Z")]:
            with self.assertRaises(ReadError):
                self.lookup(lambda _: dict(activities=[dict(self.action, **change), self.action]))


class LanguageTest(TestCase):
    def parse(self, response):
        lines = codex().splitlines()
        msg = json.loads(lines[2])
        msg["item"]["text"] = json.dumps(response)
        lines[2] = json.dumps(msg)
        with mock.patch.object(clock, "invoke", return_value="\n".join(lines)):
            found = language.interpret(["feedback"], clock.defaults(), None, 10)
        other = json.dumps(dict(json.loads(claude()), result=json.dumps(response)))
        with mock.patch.object(clock, "invoke", return_value=other) as invoke:
            same = language.interpret(["feedback"], clock.defaults(), None, 10, 1)
        self.assertEqual(invoke.call_args.args[0], 1)
        self.assertEqual(dict(same, session=None), dict(found, session=None))
        return found

    def test_closed_schema_and_no_command_fields(self):
        self.assertEqual(self.parse(dict(action="approve"))["action"], "approve")
        display = dict(clock.defaults(), zero="End!")
        self.assertEqual(self.parse(dict(action="revise", display=display))["action"], "revise")
        for obj in [dict(action="approve", shell="x"), dict(action="revise", display=clock.defaults()),
                    dict(action="revise", display=dict(display, zero="run a command")),
                    dict(action="revise", display=dict(display, colors=["url(x)"]*6)), {},
                    dict(action="clarify", question="arbitrary")]:
            self.assertEqual(self.parse(obj)["question"], "invalid")
        self.assertEqual(self.parse(dict(action="clarify", question="scope"))["question"], "scope")

    def test_boundaries(self):
        self.assertEqual([item["value"] for item in preview(dict(clock.defaults(), format="MM:SS.s"))],
                         ["02:00.1", "02:00.0", "02:00.0", "00:01.0", "00:00.1", "Time!"])
        self.assertEqual(clock.render(120001, dict(clock.defaults(), format="seconds_s")), "121s")
        self.assertEqual(clock.render(1, dict(clock.defaults(), format="M:SS")), "0:01")

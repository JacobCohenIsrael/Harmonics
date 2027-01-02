"""No network calls. Model independent coordinator decisions and provider receipts."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
from unittest import TestCase, mock

from board_connections import ReadError
import project
from stage_flow import Handoffs, Journal, route_names
import board_drill as drill
import board_job
import trello_board

ROUTE = json.loads((project.ROOT / "examples/workflow.example.json").read_text())


class HandoffTest(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.home / "run.json"
        self.flow = Handoffs(ROUTE, Journal(self.path, ROUTE))
        self.send = mock.Mock()
        self.enterContext(mock.patch("builtins.print"))

    def move(self, source, target, actor):
        sample = self.flow.observe("test", source)
        plan = dict(sample, status="move", current=source, target=target, actor=actor)
        self.flow.apply(sample, plan, lambda _: None, self.send)

    def test_matching_block_is_terminal_instead_of_a_poll_timeout(self):
        sample = self.flow.observe("test", "Selected")
        with mock.patch("board_job.http.client.HTTPConnection") as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({"counts": {"running": 0},
                                                     "board": {"flow": dict(sample, status="blocked")}})
            with self.assertRaisesRegex(ReadError, "Coordinator blocked"):
                board_job.decision_for(sample, self.home/"stop")
            connect.assert_called_once()

    def test_restart_after_lost_response_never_resends_and_holds_for_a_person(self):
        self.send.side_effect = TimeoutError()
        self.move("Selected", "Draft", "Coordinator")
        self.flow = Handoffs(ROUTE, Journal(self.path, ROUTE))
        self.send.side_effect = None
        self.move("Draft", "Proof", "Simulated writer")
        self.move("Proof", "Signoff", "Simulated editor")
        sample = self.flow.observe("test", "Signoff")
        self.assertEqual(len(sample["receipts"]), 3)
        self.assertTrue(self.flow.complete)
        self.flow.apply(sample, {}, None, self.send)
        self.assertEqual(self.send.call_args_list, [mock.call(s) for s in ("Draft", "Proof", "Signoff")])
        self.assertEqual(self.flow.events[-1]["result"], "simulated_pass")
        with self.assertRaises(ReadError):
            Journal(self.path, {"changed": True})

    def test_unconfirmed_move_or_unexpected_jump_freezes(self):
        self.move("Selected", "Draft", "Coordinator")
        self.assertTrue(self.flow.observe("test", "Selected")["halted"])
        self.assertTrue(self.flow.observe("test", "Draft")["halted"])
        self.assertEqual(self.send.call_count, 1)

    def test_invalid_route_stale_sample_and_wrong_target_are_rejected(self):
        for change in [{"gate": "draft"}, {"steps": []}, {"command": "unexpected"}]:
            with self.assertRaises(ReadError):
                route_names(dict(ROUTE, **change))
        old = self.flow.observe("test", "Selected")
        sample = self.flow.observe("test", "Selected")
        with self.assertRaises(ReadError):
            self.flow.apply(old, old, None, self.send)
        with self.assertRaises(ReadError):
            self.move("Selected", "Signoff", "Coordinator")
        self.send.assert_not_called()


class AdapterTest(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(project, "HOME", self.home))
        self.enterContext(mock.patch("builtins.print"))
        self.scope = ("a" * 24, "b" * 24)
        self.enterContext(mock.patch.object(trello_board.reader, "running_scope", return_value=self.scope))
        self.deliver = self.enterContext(mock.patch.object(trello_board.reader, "deliver"))
        self.apps = self.enterContext(mock.patch.object(trello_board, "codex_apps"))
        self.decide = self.enterContext(mock.patch.object(drill, "decision_for"))
        self.decide.side_effect = lambda sample, stop: dict(sample, status="move", actor="Coordinator",
                                                           current="Selected", target="Draft")
        self.stop = self.home / "stop"
        self.grant = {"board": self.scope[0], "workspace": self.scope[1], "card": "c"*24,
                      "title": "[DRILL] Sample", "description": "Fixture",
                      "lists": [{"stage": stage, "id": key*24} for stage, key in zip(route_names(ROUTE), "def01")],
                      "expires": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()}
        self.snapshot = {"id": "a"*24, "name": "Board",
                         "tickets": [{"title": self.grant["title"], "id": "c"*24,
                                      "identifier": "Test1234", "stage": "e"*24}],
                         "stages": [{"name": col["stage"], "id": col["id"]} for col in self.grant["lists"]]}
        for folder, data in [("grants", self.grant), ("workflows", ROUTE),
                             ("projects", {"provider": "trello", "connection": "mcp",
                                           "scope": {"board_id": self.scope[0], "workspace_id": self.scope[1]}})]:
            (self.home / folder).mkdir()
            (self.home / folder / "sample.json").write_text(json.dumps(data))
        self.runner = drill.Drill("sample", self.stop)
        self.card = {"id": self.runner.board.ari("card", "c"*24), "boardId": self.runner.board.ari("board", "a"*24),
                     "listId": self.runner.board.ari("list", "e"*24), "closed": False, "name": self.grant["title"],
                     "description": "Fixture", "comments": []}
        self.channel = self.apps.return_value.__enter__.return_value
        self.channel.return_value = self.card

    def test_only_the_approved_card_and_destination_are_sent(self):
        self.runner.publish(self.snapshot)
        self.assertEqual(self.apps.call_args_list, [mock.call("trello.trelloReadCard", "get"),
                                                    mock.call("trello.trelloWriteCard", "move")])
        self.assertEqual(self.channel.call_args, mock.call({"cardId": self.card["id"],
                                                           "listId": self.runner.board.ari("list", "f"*24)}))

    def test_edited_description_stops(self):
        self.card["description"] = "different"
        self.runner.publish(self.snapshot)
        self.apps.assert_called_once_with("trello.trelloReadCard", "get")
        self.assertTrue(self.runner.flow.state["halted"])

    def test_expiry_stops_even_when_triggered(self):
        self.runner.expires = datetime.now(timezone.utc) - timedelta(minutes=1)
        self.runner.publish(self.snapshot)
        self.apps.assert_not_called()
        self.decide.assert_not_called()

    def test_missing_ticket_or_renamed_column_never_triggers(self):
        self.snapshot["stages"][2]["name"] = "Something else"
        self.runner.publish(self.snapshot)
        self.assertTrue(self.runner.flow.state["halted"])
        self.apps.assert_not_called()

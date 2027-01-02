"""Offline checks for the board contract and the providers behind it."""
from contextlib import nullcontext
from pathlib import Path
import re
from unittest import TestCase, mock

import board_fixture
from board_connections import ReadError, TemporaryReadError
from board_fixture import LINK, Service, TransitionBoard, status
import development_shift
import project
import ticket_board
from ticket_board import OPERATIONS
import trello_board
from trello_board import TrelloBoard

BOARD, SPACE, CARD, LIST = "a"*24, "b"*24, "c"*24, "d"*24
ARI = "ari:cloud:trello::"


def trello(connection="mcp"):
    return TrelloBoard(dict(board_id=BOARD, workspace_id=SPACE), connection)


class Contract(TestCase):
    def test_job_is_refused_before_work_when_its_connection_is_incomplete(self):
        for board, missing in ((trello("rest"), "move a ticket"),
                               (TransitionBoard(Service(), "reader"), "read stage history or move a ticket")):
            with (mock.patch.object(development_shift, "private_file", return_value=dict(project="demo")),
                  mock.patch.object(project, "load_project", return_value=board),
                  mock.patch.object(development_shift.Development, "configure") as configure):
                with self.assertRaisesRegex(ReadError, "cannot .*" + missing):
                    development_shift.Development("job", mock.Mock())
                configure.assert_not_called()

    def test_unknown_connection_or_operation_never_selects_another_one(self):
        with self.assertRaisesRegex(ReadError, "Unsupported Trello connection"):
            trello("other")
        with mock.patch.dict(trello_board.CHANNELS, mcp=mock.Mock()) as channels:
            with self.assertRaises(ReadError):
                trello("rest").move(CARD, LIST, mock.Mock())
            channels["mcp"].assert_not_called()

    def test_fields_have_one_name_at_a_time(self):
        for record in (dict(ticket="x"), dict(card="x")):
            self.assertEqual(ticket_board.field(record, "ticket"), "x")
        with self.assertRaisesRegex(ReadError, "not both"):
            ticket_board.field(dict(ticket="x", card="x"), "ticket")
        self.assertIsNone(ticket_board.field({}, "tester", None))
        with self.assertRaises(KeyError):
            ticket_board.field({}, "stages")
        self.assertEqual([ticket_board.stage_key(p) for p in (dict(card="x"), dict(ticket="x"))], ["list_id", "stage_id"])

    def test_same_trello_job_in_earlier_and_neutral_names(self):
        stages = dict(Ready=LIST, Done="e"*24)
        earlier = dict(board=BOARD, workspace=SPACE, card=CARD, lists=stages)
        neutral = dict(scope=dict(board_id=BOARD, workspace_id=SPACE), ticket=CARD, stages=stages)
        for policy in (earlier, neutral):
            self.assertEqual(trello().bind(policy), (CARD, stages))
        for policy in (dict(earlier, scope=neutral["scope"]), dict(earlier, workspace="f"*24), dict(earlier, card="PLAN-7"),
                       dict(earlier, lists=dict(Ready=LIST, Done=LIST)), dict(ticket=CARD, stages=stages)):
            with self.assertRaises(ReadError):
                trello().bind(policy)

    def test_providers_reject_each_others_identifiers(self):
        other = TransitionBoard(Service())
        self.assertEqual(other.identifier(LINK), "PLAN-7")
        self.assertEqual(trello().identifier("https://trello.com/c/ABcd1234"), "ABcd1234")
        for board, ticket, link, person in ((trello(), "PLAN-7", LINK, board_fixture.MEMBER),
                                            (other, CARD, "https://trello.com/c/ABcd1234", ARI + "user/" + "a"*24)):
            for check, value in ((board.check_id, ticket), (board.identifier, link), (board.check_member, person)):
                with self.assertRaises(ReadError):
                    check(value)

    def test_move_uses_the_one_permitted_transition(self):
        service = Service(stage="Ready")
        board, check = TransitionBoard(service), mock.Mock()
        with self.assertRaisesRegex(ReadError, "No single permitted transition"):
            board.move("PLAN-7", status("Done"), check)
        service.transitions[status("Ready")].append(dict(id="shortcut", to=status("Develop")))
        with self.assertRaises(ReadError):
            board.move("PLAN-7", status("Develop"), check)
        check.assert_not_called()
        self.assertEqual(service.sent, [])
        service.transitions[status("Ready")].pop()
        service.lose.add("transition")
        with self.assertRaises(TemporaryReadError):
            board.move("PLAN-7", status("Develop"), check)
        # The caller reads back. The provider itself never repeats the write.
        self.assertEqual(service.sent, [("transition", "go-develop")])
        self.assertEqual(board.last_move("PLAN-7")["target"], status("Develop"))

    def test_only_providers_know_provider_tools(self):
        known = {"trello_board.py", "trello_read.py", "trello_drill.py", "project.py"}
        for path in Path(ticket_board.__file__).parent.glob("*.py"):
            if path.name in known or path.name.startswith(("test_", "check_")):
                continue
            with self.subTest(path.name):
                self.assertIsNone(re.search(r"trello(Read|Write)|(import|from) trello|ari:cloud", path.read_text(encoding="utf-8")))


class Trello(TestCase):
    def calls(self, replies):
        seen = []
        def connect(tool, action):
            def call(args):
                seen.append((tool, action, dict(args)))
                return replies.pop(0)
            return nullcontext(call)
        self.enterContext(mock.patch.dict(trello_board.CHANNELS, mcp=connect))
        return seen

    def test_operations_use_the_fixed_tools(self):
        def name(kind, value):
            return f"{ARI}{kind}/workspace/{SPACE}/{value}"
        order = []
        seen = self.calls([{}, {}, dict(id=ARI + "user/" + "e"*24)])
        trello().move(CARD, LIST, lambda: order.append(len(seen)))
        trello().comment(CARD, "Hello", lambda: order.append(len(seen)))
        trello().member()
        self.assertEqual(seen, [("trelloWriteCard", "move", dict(cardId=name("card", CARD), listId=name("list", LIST))),
                                ("trelloWriteCard", "add_comment", dict(cardId=name("card", CARD), text="Hello")),
                                ("trelloReadMember", "get_me", {})])
        self.assertEqual(order, [0, 1])

    def test_failed_final_check_sends_nothing(self):
        seen = self.calls([])
        with self.assertRaises(ReadError):
            trello().move(CARD, LIST, mock.Mock(side_effect=ReadError("stopped")))
        self.assertEqual(seen, [])

    def test_history_is_bounded_and_ignores_other_tickets(self):
        def name(kind, value):
            return f"{ARI}{kind}/workspace/{SPACE}/{value}"
        def event(card):
            return dict(id="1", date="2026-01-01T00:00:00Z", card=dict(id=name("card", card)),
                        listBefore=dict(id=name("list", LIST)), listAfter=dict(id=name("list", "e"*24)))
        seen = self.calls([dict(activities=[event("f"*24)], hasMore=True, nextCursor="next"),
                           dict(activities=[event(CARD)], hasMore=False)])
        self.assertEqual(trello().last_move(CARD)["target"], "e"*24)
        self.assertEqual(seen[1][2]["cursor"], "next")
        self.calls([dict(activities=[], hasMore=True, nextCursor="next")]*5)
        with self.assertRaisesRegex(ReadError, "Could not locate"):
            trello().last_move(CARD)

    def test_coordinator_still_receives_its_own_format(self):
        snap = dict(id=BOARD, name="Plan", stages=[dict(id=LIST, name="Ready")], captured_at="now",
                    tickets=[dict(id=CARD, identifier="ABcd1234", title="Title", stage=LIST)])
        self.assertEqual(trello().payload(snap, dict(phase="x")),
                         dict(id=BOARD, name="Plan", lists=[dict(id=LIST, name="Ready")], captured_at="now",
                              cards=[dict(id=CARD, idBoard=BOARD, idList=LIST, name="Title", shortLink="ABcd1234",
                                          closed=False)], simulation=dict(phase="x")))
        self.assertNotIn("simulation", trello().payload(snap))

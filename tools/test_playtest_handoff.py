"""The board carries evidence and tester statements, never operational permissions."""
from types import SimpleNamespace
from unittest import TestCase, mock

from board_connections import ReadError, TemporaryReadError
import playtest_handoff as pt
import project_checks
from station_web import Panel
from trello_board import TrelloBoard


class PlaytestDeliveryTests(TestCase):
    def setUp(self):
        self.actor="ari:cloud:trello::user/"+"a"*24
        self.tester="ari:cloud:trello::user/"+"b"*24
        self.comments=[]
        self.report=dict(number=19,head="1"*40,images="2"*40)
        self.job=mock.Mock(info=dict(summary="Preview",tester_ari=self.tester),
                           p=dict(capture="Matched pair"),route=dict(gate="Test"),
                           s=dict(draft=self.report,verified=dict(tests=dict(count=5))))
        self.job.checks=project_checks.adapter(None,self.job.p)
        self.job.pr.repo="org/game"
        self.job.pr.dir="history/test"
        self.job.flow.complete=True
        self.job.validate.side_effect=lambda _:dict(comments=self.comments)
        self.job.board=TrelloBoard(dict(board_id="a"*24,workspace_id="b"*24),"mcp")
        self.enterContext(mock.patch.object(TrelloBoard,"member",return_value=self.actor))
        self.enterContext(mock.patch.object(pt,"verify_draft"))
        self.send=self.enterContext(mock.patch.object(pt,"post",side_effect=self.post))

    def post(self,job,text):
        self.comments.append(dict(id="note",author=dict(id=self.actor),text=text,date="2027-01-01T10:00:00Z"))

    def test_legacy_gate_links_are_immutable_and_posted_once(self):
        pt.deliver(self.job,self.report)
        pt.deliver(self.job,self.report)
        self.send.assert_called_once()
        self.job.transition.assert_not_called()
        text=self.comments[0]["text"]
        self.assertIn("/pull/19",text)
        for part in ("before","after"):
            self.assertIn("/blob/"+"2"*40+"/history/test/"+part+".png",text)

    def test_uncertain_send_never_repeats_and_blocks_transition(self):
        self.job.flow.complete=False
        self.send.side_effect=TemporaryReadError("timeout")
        for _ in range(2):
            with self.assertRaisesRegex(ReadError,"unconfirmed"):
                pt.deliver(self.job,self.report)
        self.send.assert_called_once()
        self.job.transition.assert_not_called()

    def test_reconcile_lost_reply_and_reject_comment_tampering(self):
        def lost(job,text):
            self.post(job,text)
            raise TemporaryReadError("timeout")
        self.send.side_effect=lost
        pt.deliver(self.job,self.report)
        self.comments[0]["text"]="Different PR"
        with self.assertRaises(ReadError):
            pt.deliver(self.job,self.report)
        self.send.assert_called_once()

    def test_only_tester_feedback_after_both_milestones(self):
        pt.deliver(self.job,self.report)
        for ident,actor,stamp in (("old",self.tester,"09:59:00"),("early",self.tester,"10:00:01"),
                                  ("other",self.actor,"10:01:01"),("valid",self.tester,"10:01:02")):
            self.comments.append(dict(id=ident,author=dict(id=actor),text="Please change it",
                                      date="2027-01-01T"+stamp+"Z"))
        self.assertEqual([c["id"] for c in pt.responses(self.job,dict(date="2027-01-01T10:01:00Z"))],["valid"])
        self.assertEqual([c["id"] for c in pt.responses(self.job,dict(date="2027-01-01T09:50:00Z"))],["early","valid"])
        self.job.accept.assert_not_called()

    def test_waiting_has_no_approval_and_operator_can_only_launch_editor(self):
        panel=Panel({})
        panel.update(mode="waiting",gate=dict(kind="feedback",nonce="n",binding="b"),can_playtest=True)
        with self.assertRaises(ReadError):
            panel.decide(dict(nonce="n",binding="b"))
        panel.decide(dict(nonce="n",binding="b",open_playtest=True))
        self.assertTrue(panel.answer["open_playtest"])

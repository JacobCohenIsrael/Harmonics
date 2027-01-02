"""Ready-for-review contract tests with no live credentials, network or git writes."""
from copy import deepcopy
import json
import subprocess
from types import SimpleNamespace
from unittest import TestCase, mock

from board_connections import ReadError
import review_ready as ready


class ReviewHandoffTest(TestCase):
    def setUp(self):
        self.url = "https://github.com/org/game/pull/22"
        self.v = dict(pr=self.url,head="b"*40,base="release",destination="Ready to Merge",
                      patch="patch",evidence="images",editor="passed",device="waived")
        state = dict(binding="binding",patch="patch",reviewed=dict(patch="patch",evidence="images"),
                     draft=dict(head=self.v["head"],number=22,url=self.url,confirmed="time"))
        self.job = SimpleNamespace(info={"repo":"org/game"},p={},s=state,j=mock.Mock(),allowed=mock.Mock(),
                                   checkout=SimpleNamespace(p={}))
        self.pr = dict(number=22,html_url=self.url,node_id="PR_22",draft=True,auto_merge=None,
                       base=dict(repo=dict(full_name="org/game")))
        self.head = self.enterContext(mock.patch.object(ready,"verified_head",return_value=self.v["head"]))
        self.writes = []
        self.lose = self.ignore = False
        self.enterContext(mock.patch.object(ready.subprocess,"run",side_effect=self.run_gh))

    def run_gh(self, args, **opts):
        if args == ["gh","api","--hostname","github.com","repos/org/game/pulls/22"]:
            return SimpleNamespace(stdout=json.dumps(self.pr).encode())
        self.assertEqual(args,["gh","pr","ready",self.url])
        self.assertTrue(self.job.s["review_ready"]["requested"])
        self.assertTrue(self.job.j.save.called)
        self.writes.append(args)
        if not self.ignore:
            self.pr["draft"] = False
        if self.lose:
            raise subprocess.TimeoutExpired(args,30)

    def test_confirmation_and_replay(self):
        ready.ensure_ready(self.job,self.v)
        receipt = deepcopy(self.job.s["review_ready"])
        self.assertTrue(receipt["confirmed"])
        self.assertEqual(self.head.call_count,2)
        ready.ensure_ready(self.job,self.v)
        self.assertEqual(receipt,self.job.s["review_ready"])
        self.assertEqual(len(self.writes),1)

    def test_timeout_after_success_only_reads_back(self):
        self.lose = True
        ready.ensure_ready(self.job,self.v)
        self.assertTrue(self.job.s["review_ready"]["confirmed"])
        self.assertEqual(len(self.writes),1)

    def test_timeout_without_readback_never_replays_mutation(self):
        self.lose = self.ignore = True
        for _ in range(2):
            with self.assertRaises(ReadError):
                ready.ensure_ready(self.job,self.v)
        self.assertNotIn("confirmed",self.job.s["review_ready"])
        self.assertEqual(len(self.writes),1)

    def test_already_ready_does_not_write(self):
        self.pr["draft"] = False
        ready.ensure_ready(self.job,self.v)
        self.assertTrue(self.job.s["review_ready"]["already_ready"])
        self.assertFalse(self.writes)

    def test_reject_wrong_pr_auto_merge_or_incomplete_acceptance(self):
        for key, value in (("auto_merge",{"enabled":True}),("number",21),("html_url",self.url+"0")):
            with mock.patch.dict(self.pr,{key:value}), self.assertRaises(ReadError):
                ready.ensure_ready(self.job,self.v)
        for key, value in (("device","pending"),("destination","Done"),("head","c"*40)):
            with self.assertRaises(ReadError):
                ready.ensure_ready(self.job,dict(self.v,**{key:value}))
        self.assertFalse(self.writes)

    def test_revision_change_during_readback_blocks_confirmation(self):
        self.head.side_effect = [self.v["head"],"c"*40]
        with self.assertRaises(ReadError):
            ready.ensure_ready(self.job,self.v)
        self.assertNotIn("confirmed",self.job.s["review_ready"])

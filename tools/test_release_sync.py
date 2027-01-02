"""Failure boundaries for automatic release tracking. No network or Editor."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock

from board_connections import ReadError
from pilot_pr import Draft, BaseAdvanced
from release_sync import checkpoint, paths


class ReleaseSafety(TestCase):
    def setUp(self):
        self.base, self.tip = "a"*40,"b"*40
        self.policy = dict(branch="task",base=self.base, files=["Assets/View.prefab"],
                           design={"approved":{"files":{"Assets/Font.asset":"pinned"}}})
        self.job = SimpleNamespace(p=self.policy,checkout=SimpleNamespace(root=Path("."),p=self.policy),
                                   name="fixture",info={},flow=SimpleNamespace(complete=True))
        self.pr = self.job.pr = Draft(self.job,dict(repo="org/repo",base_branch="target"))
        self.pr.api=mock.Mock(return_value={"private":True})
        self.pr.run=mock.Mock()

    def test_moved_target_distinct_from_collision_and_missing_ref(self):
        target=self.tip+"\trefs/heads/target"
        for rows in ("",target+"\n"+self.base+"\trefs/heads/task",self.tip+"\trefs/heads/elsewhere"):
            self.pr.git=mock.Mock(side_effect=[self.pr.origin,self.pr.origin,rows])
            with self.assertRaises(ReadError) as failure:
                self.pr.remote()
            self.assertNotIsInstance(failure.exception,BaseAdvanced)
        self.pr.git=mock.Mock(side_effect=[self.pr.origin,self.pr.origin,target])
        with self.assertRaises(BaseAdvanced) as change:
            self.pr.remote()
        self.assertEqual(change.exception.head,self.tip)

    def test_no_merge_on_divergence_overlap_or_checkout_rules(self):
        for path in ("Assets/View.prefab","ASSETS/font.asset",".gitattributes","Folder/.gitmodules"):
            self.pr.git=mock.Mock(side_effect=["",self.base])
            self.pr.run.return_value=(path+"\0").encode()
            with self.assertRaises(ReadError):
                paths(self.job,self.tip)
            self.assertEqual([x.args[0] for x in self.pr.git.call_args_list],["fetch","merge-base"])
        self.pr.git=mock.Mock(side_effect=["","c"*40])
        with self.assertRaisesRegex(ReadError,"diverged"):
            paths(self.job,self.tip)

    def test_no_sync_after_mutation_or_uncertain_status(self):
        base=dict(applied=1,proposal={"set":1},consumed=dict.fromkeys(["implement","apply","review","handoff"]))
        for flag in ("draft","accepted","pending","inflight","running","halted"):
            self.job.s=dict(base,**{flag:True})
            with self.assertRaises(ReadError):
                checkpoint(self.job)

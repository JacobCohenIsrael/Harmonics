"""Tests for merge verification and the only permitted terminal move. No external calls."""
from unittest import TestCase, mock
import json
import subprocess

from board_connections import ReadError, TemporaryReadError
import development as dev
import merge_monitor as mm


class MergeTest(TestCase):
    def setUp(self):
        self.scope = dict(repo="org/repo",node="PR_fixture",url="https://github.com/org/repo/pull/8",
                          number=8,head="a"*40,target="release",branch="topic",card="card")
        repo = dict(full_name=self.scope["repo"])
        self.pr = dict(node_id="PR_fixture",number=8,html_url=self.scope["url"],
                       base=dict(repo=repo,ref="release"),head=dict(repo=repo,ref="topic",sha="a"*40),
                       state="open",merged=False,draft=False,auto_merge=None,mergeable=True,
                       mergeable_state="clean",merge_commit_sha="e"*40)
        m = self.m = object.__new__(mm.MergeMonitor)
        m.bound, m.path, m.key = self.scope,"/pulls/8","key"
        m.record, m.log = dict(pending=None), mock.Mock()
        m.allowed, m.check_ticket, m.validate, m.move = mock.Mock(),mock.Mock(),mock.Mock(),mock.Mock()
        m.verdict = dict(destination="Ready to Merge")
        m.board_stage = mock.Mock(return_value="Ready to Merge")
        m.pr = mock.Mock(slug="repos/org/repo")
        m.pr.api.return_value = self.pr
        self.branch = dict(commit=dict(sha="b"*40),protected=False)
        m.target = mock.Mock(return_value=self.branch)
        self.repo = dict(allow_merge_commit=True,delete_branch_on_merge=False,permissions=dict(push=True))
        self.view = dict(headRefOid=self.scope["head"],baseRefName="release",state="OPEN",isDraft=False,
                         reviewDecision="",autoMergeRequest=None,latestReviews=[],statusCheckRollup=[],
                         mergeable="MERGEABLE",mergeStateStatus="CLEAN")
        self.permit = dev.digest(["normal-merge-v1","key","b"*40,True])

    def merged(self):
        self.pr.update(state="closed",merged=True,merged_at="2027-01-01T01:00:00Z",merge_commit_sha="b"*40)

    def test_approval_is_not_a_merge(self):
        self.view.update(reviewDecision="APPROVED")
        self.m.tick()
        self.m.move.assert_not_called()
        self.m.pr.run.assert_not_called()
        self.assertIn("checked",self.m.record)

    def test_closed_wrong_head_and_wrong_release_stop(self):
        for path,field,value in ((None,"state","closed"),("head","sha","d"*40),
                                 ("base","ref","main"),(None,"node_id","another"),(None,"draft",True)):
            with mock.patch.dict(self.pr[path] if path else self.pr,{field:value}), self.assertRaises(ReadError):
                self.m.tick()
        self.m.move.assert_not_called()

    def test_merge_is_in_target_then_move_exactly_once(self):
        self.merged()
        self.m.board_stage.side_effect=["Ready to Merge","Done"]
        self.m.tick()
        self.m.move.assert_called_once_with("Done")
        self.assertEqual(self.m.record["verified"]["commit"],"b"*40)
        self.assertTrue(self.m.record["completed"])
        self.m.watch("key",None,False)
        self.m.move.assert_called_once()

    def test_subsequent_target_commits_and_unrelated_history(self):
        compare = mock.Mock(return_value=dict(status="ahead",merge_base_commit=dict(sha="a"*40)))
        mm.on_branch("a"*40,"b"*40,compare)
        compare.return_value.update(status="diverged")
        with self.assertRaises(ReadError):
            mm.on_branch("a"*40,"b"*40,compare)
        self.merged()
        self.branch["commit"]["sha"]="c"*40
        self.m.pr.api.side_effect=[self.pr,self.pr,compare.return_value]
        with self.assertRaises(ReadError):
            self.m.tick()
        self.m.move.assert_not_called()

    def test_uncertain_board_write_is_read_back_never_retried(self):
        self.merged()
        self.m.move.side_effect=TemporaryReadError("lost")
        for _ in range(2):
            with self.assertRaises(ReadError):
                self.m.tick()
        self.m.board_stage.return_value="Done"
        self.m.tick()
        self.m.move.assert_called_once()
        self.assertTrue(self.m.record["completed"])

    def test_no_checks_needs_explicit_scope_and_unprotected_target(self):
        def check(grant):
            return mm.ready_for_merge(self.scope,self.pr,self.branch,self.view,self.repo,grant)
        with self.assertRaises(ReadError):
            check(False)
        self.assertTrue(check(True))
        self.branch.update(protected=True,protection=dict(required_status_checks=dict(contexts=["build"])))
        with self.assertRaises(ReadError):
            check(True)
        self.view.update(statusCheckRollup=[dict(name="build",status="COMPLETED",conclusion="FAILURE")])
        self.assertFalse(check(True))
        self.view["statusCheckRollup"][0]["conclusion"]="SUCCESS"
        self.assertTrue(check(False))
        self.view["statusCheckRollup"][0]["name"]="other"
        self.assertFalse(check(False))
        self.view.update(reviewDecision="CHANGES_REQUESTED")
        with self.assertRaises(ReadError):
            check(True)

    def test_wrong_approval_or_release_has_no_write(self):
        self.m.pr.api.side_effect=lambda path="": self.pr if path else self.repo
        self.m.pr.run.return_value=json.dumps(self.view).encode()
        for permit in ("wrong",self.permit):
            if permit == self.permit:
                self.branch["commit"]["sha"]="c"*40
            with self.assertRaises(ReadError):
                self.m.tick(permit,True)
        self.assertTrue(all(c.args[:3]==("gh","pr","view") for c in self.m.pr.run.call_args_list))
        self.m.move.assert_not_called()

    def test_one_shot_merge_uses_exact_head_and_never_retries_on_timeout(self):
        self.m.pr.api.side_effect=lambda path="":self.pr if path else self.repo
        self.m.pr.run.side_effect=[json.dumps(self.view).encode(),subprocess.TimeoutExpired("fixture",1)]
        self.m.tick(self.permit,True)
        self.m.tick(self.permit,True)
        self.assertEqual(self.m.pr.run.call_count,2)
        args=self.m.pr.run.call_args.args
        self.assertIn("sha="+self.scope["head"],args)
        self.assertIn("merge_method=merge",args)
        self.assertIn("repos/org/repo/pulls/8/merge",args)
        self.m.move.assert_not_called()

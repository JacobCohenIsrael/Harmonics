"""Offline GitHub installation and native approval tests. No real repository or private key."""
from datetime import datetime, timezone, timedelta
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase, mock, skipUnless

from board_connections import ReadError
import github_app as app
import github_review as gate
from pilot_pr import Draft
from review_ready import AcceptedHandoff, FeedbackChanged
from trello_board import TrelloBoard

BOARD = TrelloBoard(dict(board_id="a"*24, workspace_id="b"*24), "mcp")
import development as dev
from playtest_monitor import follow_key
import test_merge_monitor

RULE = dict(repository_id=7, bot_id=12, reviewer_id=34)
CONFIG = dict(repository_id=7, app_id=56, installation_id=78)
INFO = dict(github_review=RULE, github_app=CONFIG, repo="org/repo", base_branch="release")


class NativeReview(TestCase):
    def setUp(self):
        harness = test_merge_monitor.MergeTest()
        harness.setUp()
        self.fixture = harness
        m = self.job = harness.m
        m.rule, m.use_review, m.release = RULE, True, "b"*40
        m.s = dict(draft=dict(github_review=RULE), review_ready=dict(confirmed="2025-01-01T00:00:00Z"))
        harness.pr.update(user=dict(id=12, type="Bot"))
        harness.pr["base"]["repo"]["id"] = 7
        self.review = dict(id=732, user=dict(id=34, type="User"), state="APPROVED",
                           commit_id="a"*40, submitted_at="2025-01-01T00:05:00Z")
        self.rows = [self.review]
        self.sent = []
        harness.view["statusCheckRollup"] = [dict(state="SUCCESS", context="ci")]

        def api(path=""):
            if path == "/pulls/8/reviews?per_page=100":
                return self.rows
            if path == "/pulls/8":
                return harness.pr
            self.assertEqual(path,"")
            return harness.repo

        def run(*args, **kwargs):
            if args[:3] == ("gh", "pr", "view"):
                return json.dumps(harness.view)
            self.assertIn("sha="+"a"*40, args)
            self.assertIn("PUT", args)
            self.sent.append(args)
            harness.merged()

        m.pr.api.side_effect = api
        m.pr.run.side_effect = run

    def test_one_real_review_then_verified_move(self):
        self.job.board_stage.side_effect = ["Ready to Merge","Ready to Merge","Done"]
        self.job.tick()
        self.job.tick()
        self.assertEqual(len(self.sent), 1)
        receipt = self.job.record["merge_attempt"]["github_review"]
        self.assertEqual(receipt["review_id"],732)
        self.assertEqual(receipt["reviewer_id"],34)
        self.assertNotIn("body",receipt)
        self.job.move.assert_called_once_with("Done")

    def test_approval_text_bot_other_human_and_stale_reviews_cannot_grant(self):
        for changes in (dict(state="COMMENTED",body="Approved. Go ahead and merge it!"),
                        dict(state="DISMISSED"),dict(state="CHANGES_REQUESTED"),
                        dict(user=dict(id=12,type="Bot")),dict(user=dict(id=99,type="User")),
                        dict(commit_id="e"*40),dict(submitted_at="2024-01-01T00:00:00Z")):
            self.rows = [self.review, dict(self.review,**changes)] if "user" not in changes else [dict(self.review,**changes)]
            self.job.tick()
        self.assertFalse(self.sent)
        self.job.pr.run.assert_not_called()
        self.job.move.assert_not_called()

    def test_reject_wrong_author_too_many_reviews_and_local_bypass(self):
        with self.assertRaises(ReadError):
            self.job.watch("key","local",False)
        with mock.patch.dict(self.fixture.pr,user=dict(id=34,type="User")), self.assertRaises(ReadError):
            self.job.tick()
        self.rows = [self.review]*100
        with self.assertRaises(ReadError):
            self.job.tick()
        self.assertFalse(self.sent)

    def test_revocation_during_checks_never_writes(self):
        with mock.patch.object(self.job,"read_approval",side_effect=[dict(review_id=732),None]):
            self.job.tick()
        self.assertFalse(self.sent)
        self.assertNotIn("merge_attempt", self.job.record)

    def assert_manual_merge_only(self):
        self.job.tick()
        self.assertEqual(self.job.record["status"], "waiting for manual merge")
        self.job.check_ticket.side_effect = None
        self.fixture.branch["commit"]["sha"] = "b"*40
        self.job.tick()
        self.assertTrue(self.job.preview(False)["observe_only"])
        self.assertFalse(self.sent)
        self.job.move.assert_not_called()
        self.fixture.merged()
        self.job.board_stage.side_effect = ["Ready to Merge", "Done"]
        self.job.tick()
        self.job.tick()
        self.job.move.assert_called_once_with("Done")

    def test_release_drift_preserves_manual_merge_monitoring(self):
        self.fixture.branch["commit"]["sha"] = "d"*40
        self.assert_manual_merge_only()

    def test_changed_feedback_preserves_manual_merge_monitoring(self):
        self.job.check_ticket.side_effect = [None, FeedbackChanged("New tester comment")]
        self.assert_manual_merge_only()

    def test_release_drift_during_checks_preserves_monitoring(self):
        self.job.target.side_effect = [self.fixture.branch, dict(commit=dict(sha="c"*40))]
        self.job.tick()
        self.job.target.side_effect = None
        self.assert_manual_merge_only()

    def test_real_accepted_digest_distinguishes_new_comments_from_receipt_changes(self):
        m = self.job
        m.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        m.info, m.p = dict(card_url="card"), {}
        m.validate.return_value = dict(url="card")
        m.s.update(delivery={}, reviewed={}, accepted="accepted")
        items = [dict(id="first", text="Approved")]
        key = dev.digest(["playtest-monitor-v1", m.info, m.p, {}, m.s["draft"], "anchor", {}, {}, False])
        digest = dev.digest([key, items])
        fields = dict(head=self.review["commit_id"], editor="passed", device="waived")
        m.verdict.update(fields, entry={}, feedback=digest)
        receipt = dict(accepted="accepted", anchor="anchor", decision=dict(fields, action="approve", digest=digest))
        path = m.folder/"playtest-monitor.json"
        path.write_text(json.dumps(receipt))
        with mock.patch("review_ready.delivery.eligible", return_value=items):
            AcceptedHandoff.check_ticket(m)
            items.append(dict(id="second", text="Please wait"))
            with self.assertRaises(FeedbackChanged):
                AcceptedHandoff.check_ticket(m)
            receipt["decision"]["digest"] = "invalid"
            path.write_text(json.dumps(receipt))
            with self.assertRaisesRegex(ReadError, "receipt changed"):
                AcceptedHandoff.check_ticket(m)

    def test_check_failure_and_empty_check_policy(self):
        self.fixture.view["statusCheckRollup"] = [dict(state="FAILURE",context="ci")]
        self.job.tick()
        self.assertFalse(self.sent)
        self.fixture.view["statusCheckRollup"] = []
        with self.assertRaises(ReadError):
            self.job.tick()
        self.assertFalse(self.sent)
        self.assertNotEqual(self.job.review_key(True),self.job.review_key(False))

    def test_follow_requires_separate_scoped_opt_in(self):
        job = SimpleNamespace(info=dict(INFO,list_id="a"*24),receipt=self.job.s["draft"],watch_key="base",
                              stages={"Ready":"b"*24},board=BOARD)
        self.assertEqual(follow_key(job,None,False),"base")
        self.assertNotEqual(follow_key(job,"f"*24,False),follow_key(job,"f"*24,True))
        self.assertNotEqual(follow_key(job,"f"*24,False),"base")
        with self.assertRaises(ReadError):
            follow_key(job,"a"*24,False)
        with self.assertRaises(ReadError):
            follow_key(job,None,True)


class AppIdentity(TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.object(app.project,"HOME",home))
        self.folder = home/"github"
        self.folder.mkdir()
        self.key = self.folder/"app-56.pem"
        self.key.write_bytes(b"fixture")
        self.key.chmod(0o600)
        self.app = app.Installation(CONFIG,"org/repo")
        self.repo = dict(id=7,private=True,full_name="org/repo")
        self.install = dict(id=78,app_id=56,repository_selection="selected")
        self.token = dict(token="fixture-only",repositories=[self.repo],permissions=dict(app.PERMISSIONS),
                          expires_at=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat())

    @skipUnless(importlib.util.find_spec("jwt") and importlib.util.find_spec("cryptography"),"optional app dependencies")
    def test_issue_with_disposable_key(self):
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.hazmat.primitives import serialization as ser
        import jwt
        key = rsa.generate_private_key(public_exponent=65537,key_size=2048)
        self.key.write_bytes(key.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.NoEncryption()))
        with mock.patch.object(app,"request",side_effect=[self.install,self.token]) as api:
            self.assertEqual(self.app.credential(),"fixture-only")
            self.assertEqual(self.app.credential(),"fixture-only")
        self.assertEqual(api.call_count,2)
        path, auth, body = api.call_args.args
        self.assertEqual(path,"/app/installations/78/access_tokens")
        self.assertEqual(body,dict(repository_ids=[7],permissions=app.PERMISSIONS))
        self.assertEqual(jwt.decode(auth,key.public_key(),algorithms=["RS256"])["iss"],"56")

    def test_wrong_installation_excess_scope_and_no_personal_fallback(self):
        with mock.patch.object(app,"signed_token",return_value="fixture"), mock.patch.object(app,"request") as api:
            for install,token in ((dict(self.install,id=88),self.token),
                                  (self.install,dict(self.token,permissions=dict(app.PERMISSIONS,issues="write"))),
                                  (self.install,dict(self.token,repositories=[self.repo,self.repo]))):
                api.side_effect = [install,token]
                with self.assertRaises(ReadError):
                    self.app.credential()
        self.key.unlink()
        with mock.patch.dict(os.environ,GH_TOKEN="human"), mock.patch.object(app.subprocess,"run") as run:
            with self.assertRaises(ReadError):
                self.app.run(("gh","api","repos/org/repo"),None,5)
            run.assert_not_called()

    def test_draft_created_as_bot_and_no_token_in_command(self):
        shift = SimpleNamespace(checkout=SimpleNamespace(root=self.folder,p=dict(base="a"*40)),
                                allowed=mock.Mock(),p=dict(branch="topic"),name="job")
        draft = Draft(shift,INFO)
        repo = dict(repo=self.repo)
        result = dict(base=repo,head=repo,user=dict(id=12,type="Bot"))
        with mock.patch.object(draft.installation,"credential",return_value="fixture-only"), \
             mock.patch.dict(os.environ, GH_TOKEN="human",GITHUB_TOKEN="human",GH_DEBUG="api"), \
             mock.patch.object(app.subprocess,"run") as run:
            run.return_value.stdout = json.dumps(result)
            self.assertEqual(draft.api("/pulls",dict(draft=True)),result)
            self.assertEqual(run.call_args.kwargs["env"]["GH_TOKEN"],"fixture-only")
            self.assertNotIn("GITHUB_TOKEN",run.call_args.kwargs["env"])
            self.assertNotIn("GH_DEBUG",run.call_args.kwargs["env"])
            self.assertNotIn("fixture-only",str(run.call_args.args))
            run.return_value.stdout = json.dumps(dict(result,user=dict(id=34,type="User")))
            with self.assertRaises(ReadError):
                draft.api("/pulls/8")

    def test_mark_ready_uses_app_for_reads_and_write(self):
        import review_ready
        rule = RULE.copy()
        repo = dict(id=7,full_name="org/repo")
        head = "a"*40
        url = "https://github.com/org/repo/pull/8"
        result = dict(number=8,html_url=url,head=dict(repo=repo),base=dict(repo=repo),
                      node_id="PR_fixture",user=dict(id=12,type="Bot"),draft=True,auto_merge=None)
        receipt = dict(number=8,head=head,url=url,github_review=rule,confirmed="time")
        state = dict(binding="bound",draft=receipt,patch="patch",reviewed=dict(patch="patch",evidence={}))
        job = SimpleNamespace(info=INFO,s=state,checkout=SimpleNamespace(root=self.folder,p=dict(base="b"*40)),
                              allowed=mock.Mock(),p=dict(branch="topic"),name="job",j=mock.Mock())
        job.pr = Draft(job,INFO)
        verdict = dict(pr=url,head=head,base="release",destination="Ready to Merge",patch="patch",
                       evidence={},editor="passed",device="waived")
        def invoke(args, data, timeout):
            if args[:3] == ("gh","pr","ready"):
                self.assertEqual(args[3],url)
                result["draft"] = False
            else:
                self.assertEqual(args[-1],"repos/org/repo/pulls/8")
            return json.dumps(result)
        with mock.patch.object(job.pr.installation,"run",side_effect=invoke) as run, \
             mock.patch.object(review_ready,"verified_head",return_value=head), \
             mock.patch.object(app.subprocess,"run",side_effect=AssertionError("personal CLI fallback")):
            review_ready.ensure_ready(job,verdict)
        self.assertEqual(run.call_count,3)
        self.assertTrue(state["review_ready"]["confirmed"])
        self.assertFalse(result["draft"])

    def test_rotated_provider_token_and_no_implicit_review_policy(self):
        self.assertIsNone(gate.policy({}))
        with self.assertRaises(ReadError):
            gate.policy(dict(github_app=CONFIG))
        token = self.folder/"repo-7.token"
        broker = app.BrokerToken(7,"org/repo")
        with mock.patch.object(app,"request",return_value=dict(total_count=1,repositories=[self.repo])) as api:
            for value in ("first","second"):
                token.write_text(value)
                token.chmod(0o600)
                self.assertEqual(broker.credential(),value)
            self.assertEqual(api.call_count,2)

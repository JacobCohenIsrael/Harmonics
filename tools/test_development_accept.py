"""Test the local human gate without calling Trello or GitHub."""
from copy import deepcopy
import os
import tempfile
from pathlib import Path
from unittest import TestCase, mock

from board_connections import ReadError
import development as dev
from development_accept import check_decision, verified_head
from test_development import checkout, EDIT, FILE


class AcceptanceTests(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.p = checkout(folder)
        self.root = Path(self.p["worktree"])
        tree = dev.Checkout(self.p)
        old = tree.baseline()
        new, _ = dev.propose(old, tree.files, EDIT)
        tree.apply(old, new)
        self.state = dict(updated=dev.hashes(new), reviewed=dict(source=dev.hashes(new)))
        self.commit()
        repo = dict(full_name="org/example")
        self.head = dev.git(self.root, "rev-parse", "HEAD")
        self.pr = dict(state="open", merged=False, head=dict(repo=repo, ref="task", sha=self.head),
                       base=dict(repo=repo, ref="target", sha=self.p["base"]))

    def commit(self):
        dev.git(self.root, "add", ".")
        dev.git(self.root, "-c", "user.name=Local", "-c", "user.email=test@example.invalid",
                "commit", "-qm", "test")

    def test_pinned_head_and_base(self):
        self.assertEqual(verified_head(self.p, self.state, self.pr, "target"), self.head)
        for part, field, value in (("head", "sha", self.p["base"]), ("head", "ref", "other"),
                                   ("base", "ref", "main"), ("base", "sha", self.head),
                                   ("head", "repo", {"full_name": "other/project"})):
            pr = deepcopy(self.pr)
            pr[part][field] = value
            with self.assertRaises(ReadError):
                verified_head(self.p, self.state, pr, "target")
        for pr in (dict(self.pr, merged=True), dict(self.pr, state="closed")):
            with self.assertRaises(ReadError):
                verified_head(self.p, self.state, pr, "target")

    def test_real_release_advance(self):
        from playtest_monitor import check_release
        from types import SimpleNamespace
        import subprocess
        repo = Path(self.p["repository"])
        (repo/"Docs").mkdir()
        (repo/"Docs"/"update.md").write_text("release notes")
        def commit():
            dev.git(repo,"add",".")
            dev.git(repo,"-c","user.name=Local","-c","user.email=test@example.invalid",
                    "commit","-qm","release")
            return dev.git(repo,"rev-parse","HEAD")
        release = commit()
        draft = SimpleNamespace(base=self.p["base"],git=lambda *args: dev.git(self.root,*args),
                                run=lambda *args: subprocess.check_output(args,cwd=self.root,env=dict(os.environ)))
        self.assertEqual(check_release(draft,release),1)
        for sha in (self.p["base"],release):
            self.pr["base"]["sha"] = sha
            self.assertEqual(verified_head(self.p,self.state,self.pr,"target",verified_release=release), self.head)
        with self.assertRaises(ReadError):
            verified_head(self.p,self.state,self.pr,"target")
        (repo/FILE).write_text("game update")
        with self.assertRaises(ReadError):
            check_release(draft,commit(),previous=release)
        self.assertEqual(dev.git(self.root,"rev-parse","HEAD"),self.head)

    def test_stale_review(self):
        (self.root/FILE).write_bytes(b"class Three {}")
        with self.assertRaises(ReadError):
            verified_head(self.p, self.state, self.pr, "target")
        self.commit()
        self.pr["head"]["sha"] = dev.git(self.root, "rev-parse", "HEAD")
        with self.assertRaises(ReadError):
            verified_head(self.p, self.state, self.pr, "target")

    def test_reject_extra_files(self):
        (self.root/"extra.txt").write_bytes(b"unexpected")
        self.commit()
        self.pr["head"]["sha"] = dev.git(self.root, "rev-parse", "HEAD")
        with self.assertRaises(ReadError):
            verified_head(self.p, self.state, self.pr, "target")

    def test_repeated_check_options_are_refused(self):
        import acceptance_checks
        import development_accept as accept
        base = "x job --repo o/r --base main --destination Done --list-id 1 --human H --number 1 ".split()
        for extra in ("--editor passed --editor waived --device passed", "--check editor=passed --editor passed --device passed",
                      "--check editor=passed --check editor=waived --device passed"):
            with (mock.patch.object(accept, "Acceptance") as job, mock.patch("board_monitor.exclusive"),
                  mock.patch("sys.argv", base + extra.split()), self.subTest(extra)):
                job.return_value.accepts = acceptance_checks.of({})
                with self.assertRaisesRegex(ReadError, "Repeated acceptance check"):
                    accept.main()
                job.return_value.accept.assert_not_called()

    def test_only_matching_coordinator_decision(self):
        sample = dict(sample="request", ticket="example", receipts=["one", "two", "three"])
        plan = dict(sample, feedback=dict(revision=1), status="approve", current="Test", target="Premerge")
        check_decision(plan, sample, "Test", "Premerge")
        for field, value in (("sample", "stale"), ("ticket", "wrong"), ("receipts", []),
                             ("target", "Done"), ("status", "revise"), ("feedback", dict(revision=2))):
            with self.assertRaises(ReadError):
                check_decision(dict(plan, **{field: value}), sample, "Test", "Premerge")

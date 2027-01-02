"""No accounts, Docker daemon or model calls needed for these contract tests."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import tempfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

from board_connections import ReadError
from check_development import example
import development as dev
from development_shift import Development, grant_key
from pilot_pr import Draft
import project_checks as checks
import worker_roles as roles


def job(first="Claude CLI", second="Auto"):
    return dict(route=dict(queue="Inbox", trigger="Ready", gate="Human", steps=[
                    dict(stage="Make", worker=first), dict(stage="Inspect", worker=second)]),
                claude=dict(model="model-a", effort="medium"),
                codex=dict(model="model-b", effort="high"))


class Assignments(TestCase):
    def test_auto_prefers_another_provider_and_does_not_mutate_grant(self):
        for first, second, expected in [
            ("Claude CLI", "Auto", ["claude", "codex"]),
            ("Auto", "Codex CLI", ["claude", "codex"]),
            ("Codex CLI", "Auto", ["codex", "claude"]),
            ("Auto", "Auto", ["codex", "claude"]),
        ]:
            p = job(first, second)
            original = deepcopy(p)
            workers = roles.resolve(p)
            route = roles.route_for(p, workers)
            self.assertEqual([s["worker"] for s in route["steps"]], [roles.ACTORS[k] for k in expected])
            self.assertEqual(p, original)

    def test_missing_pinned_profile_and_untrusted_worker_fail_closed(self):
        p = job()
        del p["claude"]
        for policy in (p, job("shell"), job(second="custom command")):
            with self.assertRaises(ReadError):
                roles.resolve(policy)

    def named(self, first, second, *rows):
        p = job(first, second)
        del p["claude"], p["codex"]
        p["profiles"] = [dict(name=n, provider=v, model=m, effort="medium") for n, v, m in rows]
        return p

    def test_one_provider_can_review_itself_only_with_another_model(self):
        large, small, other = ("large", "claude", "model-l"), ("small", "claude", "model-s"), ("other", "codex", "model-o")
        for first, second, rows, expected, relation in [
            ("Auto", "Auto", (large, small), ["model-l", "model-s"], "cross-model"),
            ("Auto", "Auto", (small, large), ["model-s", "model-l"], "cross-model"),
            ("small", "large", (large, small), ["model-s", "model-l"], "cross-model"),
            ("Claude CLI", "Claude CLI", (large, small, other), ["model-l", "model-s"], "cross-model"),
            ("Auto", "Auto", (large, small, other), ["model-l", "model-o"], "cross-provider"),
            ("Auto", "small", (large, small, other), ["model-o", "model-s"], "cross-provider"),
            ("other", "Auto", (other, large), ["model-o", "model-l"], "cross-provider"),
        ]:
            with self.subTest(first=first, second=second):
                workers = roles.resolve(self.named(first, second, *rows))
                self.assertEqual([w["model"] for w in workers], expected)
                self.assertEqual(roles.independence(*workers), relation)

    def test_same_model_is_refused_before_work(self):
        single = job()
        del single["codex"]
        shared = job()
        shared["codex"]["model"] = shared["claude"]["model"]
        for policy in (single, shared, job("Claude CLI", "Claude CLI"),
                       self.named("Auto", "Auto", ("one", "claude", "model-a"), ("two", "claude", "model-a")),
                       self.named("Auto", "Auto", ("one", "claude", "model-a"), ("two", "claude", "model-a-20260101")),
                       self.named("one", "one", ("one", "claude", "model-a"), ("two", "codex", "model-b"))):
            with self.assertRaisesRegex(ReadError, "two different models"):
                roles.resolve(policy)

    def test_invalid_profile_lists_fail_closed(self):
        row = ("one", "claude", "model-a")
        for rows in ((row, row), (("one", "shell", "model-a"), row), (("Auto", "claude", "model-a"), row), ()):
            with self.assertRaises(ReadError):
                roles.resolve(self.named("Auto", "Auto", *rows))
        with self.assertRaises(ReadError):
            roles.resolve(dict(self.named("Auto", "Auto", row), codex=dict(model="model-b", effort="low")))

    def test_draft_text_states_the_relation_and_keeps_earlier_drafts(self):
        draft = Draft.__new__(Draft)
        draft.repo, draft.dir, draft.base, draft.config = "org/app", "docs", "b"*40, dict(summary="S", card_url="U")
        report = {}
        draft.job = SimpleNamespace(p=dict(capture="C"), s=dict(patch="c"*64, reports=[{}, report],
                                    reviewed=dict(evidence=dict(tests=dict(count=1)))))
        draft.job.checks = checks.adapter(None, draft.job.p)
        before = draft.body("a"*40)
        self.assertEqual(before.split("## Before and after")[1].split("\n- Independent")[0],
                         "\n\nC\n\n| Before | After |\n| --- | --- |\n"
                         "| ![Before](https://github.com/org/app/blob/"+"a"*40+"/docs/before.png?raw=true) | "
                         "![After](https://github.com/org/app/blob/"+"a"*40+"/docs/after.png?raw=true) |\n\n"
                         "## Verification\n\n- 1 focused Unity Editor tests passed.")
        self.assertIn("- Independent source review passed.\n", before)
        report["independence"] = "cross-model"
        self.assertEqual(draft.body("a"*40), before.replace("review passed.", "review passed (cross-model)."))

    def test_live_example_accepts_any_two_models(self):
        for first, second in (("claude:model-a", "codex:model-b"), ("codex:model-b", "claude:model-a"),
                              ("claude:model-a", "claude:model-c")):
            with TemporaryDirectory() as temp:
                workers = roles.resolve(example(Path(temp).resolve(), "image", first, second))
            self.assertEqual([w["provider"]+":"+w["model"] for w in workers], [first, second])

    def test_feedback_reader_uses_the_named_or_first_profile(self):
        p = self.named("Auto", "Auto", ("one", "claude", "model-a"), ("two", "codex", "model-b"))
        self.assertEqual(roles.feedback_reader(p)["name"], "one")
        self.assertEqual(roles.feedback_reader(dict(p, feedback_worker="two"))["model"], "model-b")
        self.assertEqual(roles.feedback_reader(dict(p, feedback_worker="Codex CLI"))["model"], "model-b")
        # Jobs approved before profile lists sent comments to Codex. Keep that recipient.
        self.assertEqual(roles.feedback_reader(job())["provider"], "codex")

    def test_review_requires_another_model_and_session(self):
        p = job()
        h = object.__new__(Development)
        h.workers = roles.resolve(p)
        author = dict(h.workers[0], session="first")
        h.s = dict(implementation=author)
        review = dict(h.workers[1], session="first")
        h.call = mock.Mock(return_value=(review, {}))
        with self.assertRaisesRegex(ReadError, "separate session"):
            h.dispatch("review", {})
        h.call.return_value = (dict(review, session="second"), {})
        self.assertEqual(h.dispatch("review", {})[0]["independence"], "cross-provider")
        self.assertEqual(h.call.call_args.args[0], h.workers[1])
        h.call.return_value = (dict(author, session="second"), {})
        with self.assertRaisesRegex(ReadError, "approved worker"):
            h.dispatch("review", {})
        h.call.return_value = (dict(review, session="third", model="other"), {})
        with self.assertRaisesRegex(ReadError, "approved worker"):
            h.dispatch("review", {})

    def test_role_and_effort_changes_invalidate_grant(self):
        state = dict(binding="demo")
        key = grant_key(job(), state, "apply", {})
        updated = job()
        updated["codex"]["effort"] = "low"
        for p in (job("Codex CLI", "Claude CLI"), updated):
            self.assertNotEqual(key, grant_key(p, state, "apply", {}))


class Verification(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.policy = dict(files=["sample.py"], verification=dict(
            kind="python-cases", image="sha256:"+"a"*64, function="total",
            cases=[dict(args=[1], expected=2)]))
        self.adapter = checks.adapter(self.folder, self.policy)
        self.old, self.new = {"sample.py": b"before"}, {"sample.py": b"after"}
        self.job = SimpleNamespace(s=dict(patch="key", updated=dev.hashes(self.new)), allowed=mock.Mock(),
                                   checkout=mock.Mock())
        self.job.checkout.snapshot.return_value = self.new

    def test_legacy_scope_does_not_expand(self):
        p = dict(worktree=str(self.folder), context=[], base="a"*40)
        with self.assertRaises(ReadError):
            dev.Checkout(dict(p, files=["sample.py"]))
        with self.assertRaises(ReadError):
            dev.Checkout(dict(p, **self.policy, pipeline=True))
        with self.assertRaises(ReadError):
            dev.Checkout(dict(self.policy, **p, files=["Assets/Example.cs"]))

    def test_profile_never_accepts_shell_fields_or_mutable_image(self):
        for patch in (dict(command="anything"), dict(image="latest"), dict(kind="unknown"), dict(cases=[])):
            with self.assertRaises(ReadError):
                checks.adapter(self.folder, dict(self.policy, verification=dict(self.policy["verification"], **patch)))

    def test_failed_and_changed_evidence_blocks(self):
        with mock.patch.object(checks, "run_cases", side_effect=[[0], [1]]):
            with self.assertRaisesRegex(ReadError, "cases failed"):
                self.adapter.applied(self.job, self.old, self.new)
        with self.assertRaises(ReadError):
            self.adapter.evidence(self.job.s)
        with mock.patch.object(checks, "run_cases", side_effect=[[0], [2]]):
            self.adapter.applied(self.job, self.old, self.new)
        self.assertEqual(self.adapter.evidence(self.job.s)["tests"]["count"], 1)
        with self.assertRaises(ReadError):
            self.adapter.evidence(dict(self.job.s, patch="changed"))
        report = self.folder/"cases.json"
        report.write_text(json.dumps(dict(json.loads(report.read_bytes()), after=[3])))
        with self.assertRaises(ReadError):
            self.adapter.evidence(self.job.s)

    def test_no_mount_or_expected_results_sent_to_docker(self):
        with mock.patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=b"[2]")) as run:
            self.adapter.applied(self.job, self.old, self.new)
        for call in run.call_args_list:
            args = call.args[0]
            for flag in ("--network=none", "--read-only", "--cap-drop=ALL", "--pull=never", "--user=65534:65534"):
                self.assertIn(flag, args)
            self.assertFalse(set(args) & {"-v", "--mount", "--volume", "--privileged", "-e"})
            self.assertEqual(json.loads(call.kwargs["input"])[1:], ["total", [[1]]])

    def test_invalid_result_and_container_failure_stop_the_run(self):
        for status, data in [(0, b"[]"), (1, b"[2]"), (0, b"{}")]:
            response = SimpleNamespace(returncode=status, stdout=data)
            with mock.patch.object(subprocess, "run", return_value=response), self.assertRaises(ReadError):
                self.adapter.applied(self.job, self.old, self.new)
        self.assertNotIn("case_report", self.job.s)

    def test_changed_revision_blocks_before_execution(self):
        self.job.checkout.snapshot.return_value = self.old
        with mock.patch.object(checks, "run_cases") as run, self.assertRaises(ReadError):
            self.adapter.applied(self.job, self.old, self.new)
        run.assert_not_called()

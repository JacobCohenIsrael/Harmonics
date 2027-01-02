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

    def test_spellings_of_one_model_are_the_same_model(self):
        for first, second, same in [
            ("gpt-5", "gpt-5-2025-08-07", True),
            ("claude-sonnet-4-5", "claude-sonnet-4-5-20250929", True),
            ("claude-sonnet-4-5", "claude-sonnet-4-5-20250929-latest", True),
            ("claude-sonnet-4-5-latest", "claude-sonnet-4-5-20250929", True),
            ("claude-opus-4-0", "claude-opus-4-20250514", True),
            ("claude-sonnet-4-5", "claude-sonnet-5-6", False),
            ("claude-opus-4", "claude-opus-4-1", False),
            ("gpt-5", "gpt-5.1", False),
            ("gpt-5-2025-08-07", "gpt-5-mini-2025-08-07", False),
        ]:
            policy = self.named("one", "two", ("one", "codex", first), ("two", "claude", second))
            with self.subTest(first=first, second=second):
                if same:
                    with self.assertRaisesRegex(ReadError, "two different models"):
                        roles.resolve(policy)
                else:
                    self.assertEqual([w["model"] for w in roles.resolve(policy)], [first, second])

    def test_floating_aliases_are_refused_before_a_session(self):
        names = [*roles.FLOATING, "sonnet[1m]", "opusplan[1m]", "Opus", "claude-opus", "sonnet-latest"]
        for alias in names:
            for other in ("claude-sonnet-5-6", "claude-opus-5-6"):
                policy = self.named("one", "two", ("one", "claude", other), ("two", "claude", alias))
                legacy = job()
                legacy["claude"]["model"] = alias
                for p in (policy, legacy, dict(policy, feedback_worker="one")):
                    with self.subTest(alias=alias), self.assertRaisesRegex(ReadError, "exact model ID"):
                        roles.resolve(p)
                with self.assertRaisesRegex(ReadError, "exact model ID"):
                    roles.feedback_reader(policy)
            with mock.patch("worker_cli.ask") as ask, self.assertRaisesRegex(ReadError, "exact model ID"):
                dev.session("claude", dict(model=alias, effort="medium"), {}, 1)
            ask.assert_not_called()

    def test_profile_rows_carry_only_reviewed_fields(self):
        p = job()
        p["codex"]["note"] = "private"
        self.assertEqual(roles.feedback_reader(p), dict(name="codex", provider="codex", model="model-b", effort="high"))

    def test_saved_receipts_are_checked_again(self):
        author = dict(actor="Claude CLI", model="model-a", session="one")
        review = dict(actor="Codex CLI", model="model-b", session="two", independence="cross-provider")
        def check(first=author, second=review):
            return roles.saved_review(dict(implementation=author, reports=[first, second]))
        self.assertEqual(check(), review)
        check(second={k: v for k, v in review.items() if k != "independence"})
        for first, second in [(author, dict(review, model="model-a")), (author, dict(review, model="model-a-20260101")),
                              (author, dict(review, session="one")), (author, dict(review, session=None)),
                              (author, dict(review, model="opus")), (author, dict(review, independence="cross-model")),
                              (dict(author, model="model-c"), review)]:
            with self.subTest(first=first, second=second), self.assertRaises(ReadError):
                check(first, second)
        with self.assertRaises(ReadError):
            roles.saved_review(dict(implementation=author, reports=[author]))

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

    def test_publication_checks_saved_receipts_and_design_author(self):
        author = dict(actor="Claude CLI", model="model-a", session="one")
        review = dict(actor="Codex CLI", model="model-b", session="two", result="pass")
        draft = Draft.__new__(Draft)
        draft.git, draft.remote = mock.Mock(return_value=""), mock.Mock(side_effect=AssertionError("reached GitHub"))
        draft.dir, draft.job = "docs", mock.Mock(p=dict(files=["Assets/V.prefab"], design=dict(study="s")))
        draft.job.checks = checks.adapter(Path("."), draft.job.p)
        state = dict(reviewed=dict(source={}, evidence={}, patch="c"), patch="c", implementation=author)
        draft.job.checkout.snapshot.return_value = {}
        with mock.patch.object(draft.job.checks, "evidence", return_value={}), mock.patch("design_handoff.Study") as study:
            for report, designer, message in [
                (dict(review, model="model-a"), "model-c", "two different models"),
                (dict(review, session="one"), "model-c", "separate session"),
                (review, "model-b", "wrote the design"),
            ]:
                study.return_value.author.return_value = dict(actor="Codex CLI", model=designer)
                draft.job.s = dict(state, reports=[dict(author, result="pass"), report])
                with self.assertRaisesRegex(ReadError, message):
                    draft.preview()
            study.return_value.author.return_value = dict(actor="Codex CLI", model="model-c")
            draft.job.s = dict(state, reports=[dict(author, result="pass"), review])
            with self.assertRaisesRegex(AssertionError, "reached GitHub"):
                draft.preview()

    def test_design_author_is_refused_before_the_review_session(self):
        h = object.__new__(Development)
        h.p, h.workers = dict(job(), files=["Assets/V.prefab"], design=dict(study="s")), roles.resolve(job())
        h.checks = checks.adapter(Path("."), h.p)
        h.s, h.call = dict(implementation=dict(h.workers[0], session="one")), mock.Mock()
        with mock.patch("design_handoff.Study") as study, self.assertRaisesRegex(ReadError, "wrote the design"):
            study.return_value.author.return_value = dict(actor="Codex CLI", model="model-b")
            h.dispatch("review", {})
        h.call.assert_not_called()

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
        h.checks, h.workers = checks.adapter(None, p), roles.resolve(p)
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

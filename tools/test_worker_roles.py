"""No accounts, Docker daemon or model calls needed for these contract tests."""
import base64
from copy import deepcopy
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock, skipUnless

from board_connections import ReadError
from check_development import example
import development as dev
from development_shift import Development, grant_key, granted
from pilot_pr import Draft
import project_checks as checks
import worker_cli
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
            ("claude-sonnet-5", "claude-sonnet-5.0", True),
            ("claude-sonnet-5-6", "claude-sonnet-5.6", True),
            ("claude-sonnet-5-6", "us.anthropic.claude-sonnet-5-6", True),
            ("claude-sonnet-5-6", "anthropic.claude-sonnet-5-6-20260901-v2", True),
            ("claude-sonnet-5-6", "claude-sonnet-5-6-v1", True),
            ("gpt-5", "gpt-5.0", True),
            ("gpt-5-codex", "gpt-5.0-codex", True),
            ("gpt-5", "gpt-5.5", False),
            ("gpt-5", "gpt-50", False),
            ("gpt-5-codex", "gpt-5", False),
            ("gpt-1.0.1", "gpt-1.1", False),
            ("model-v1", "model-v2", False),
            ("claude-sonnet-5", "us.anthropic.claude-sonnet-5-6-v1", False),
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
        names = [*roles.FLOATING, "sonnet[1m]", "opusplan[1m]", "Opus", "claude-opus", "sonnet-latest",
                 "gpt-latest", "latest", "LATEST", "chatgpt-latest", "us.anthropic.claude-opus"]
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
        key = grant_key("one", job(), state, "apply", {})
        updated = job()
        updated["codex"]["effort"] = "low"
        for p in (job("Codex CLI", "Claude CLI"), updated):
            self.assertNotEqual(key, grant_key("one", p, state, "apply", {}))


    def test_spent_receipts_without_the_job_name_still_verify(self):
        state = dict(binding="demo")
        earlier = dev.digest([job(), "demo", "accept", {}])
        for digest, name, valid in [(earlier, "one", True), (grant_key("one", job(), state, "accept", {}), "one", True),
                                    (grant_key("two", job(), state, "accept", {}), "one", False),
                                    (dev.digest([job(), "demo", "review", {}]), "one", False)]:
            self.assertEqual(granted(digest, name, job(), state, "accept", {}), valid)

    def test_global_codex_instructions_are_refused(self):
        with TemporaryDirectory() as home, mock.patch.object(worker_cli.Path, "home", return_value=Path(home)), \
             mock.patch("worker_cli.subprocess.run") as run:
            (Path(home)/".codex").mkdir()
            for name in ("AGENTS.md", "AGENTS.override.md"):
                file = Path(home)/".codex"/name
                file.write_text("Always add a footer")
                with self.assertRaisesRegex(ReadError, "approved input"):
                    worker_cli.invoke(worker_cli.command(0, "model-a", "low", ""), "task", 1)
                file.write_text("\n")
                worker_cli.no_global_instructions()
            run.assert_not_called()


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

    def test_resumed_dashboard_shows_failures_as_failures(self):
        ui = mock.Mock()
        with mock.patch.object(checks, "run_cases", side_effect=[[0], [1]]), self.assertRaises(ReadError):
            self.adapter.applied(self.job, self.old, self.new)
        self.adapter.show(ui)
        self.assertEqual(ui.update.call_args.kwargs["after"], dict(count=1, passed=0))
        self.assertIn("FAILED, expected 2", ui.update.call_args.kwargs["comparison"])
        with mock.patch.object(checks, "run_cases", side_effect=[[0], [2]]):
            self.adapter.applied(self.job, self.old, self.new)
        self.adapter.show(ui)
        self.assertEqual(ui.update.call_args.kwargs["after"], dict(count=1, passed=1))
        self.assertNotIn("FAILED", ui.update.call_args.kwargs["comparison"])

    def test_published_table_comes_from_the_validated_report(self):
        with mock.patch.object(checks, "run_cases", side_effect=[[0], [2]]):
            self.adapter.applied(self.job, self.old, self.new)
        report = self.adapter.validated(self.job.s)
        (self.folder/"cases.json").write_text(json.dumps(dict(report, after=[99])))
        with self.assertRaises(ReadError):
            self.adapter.artifacts(self.job.s)
        with mock.patch.object(self.adapter, "validated", return_value=report):
            self.assertNotIn(b"99", self.adapter.artifacts(self.job.s)["comparison.md"])

    def test_manual_shift_needs_acceptance_checks_before_any_work(self):
        from development_shift import Development
        policy = dict(job(), **self.policy, lists={}, card="c"*24)
        policy["lists"] = {s: str(i)*24 for i, s in enumerate(
            [policy["route"]["queue"], policy["route"]["trigger"], *(s["stage"] for s in policy["route"]["steps"]),
             policy["route"]["gate"]])}
        policy.update(issued="2026-01-01T10:00:00Z", expires="2026-01-01T10:30:00Z")
        with mock.patch("development_shift.dev.Checkout") as checkout:
            with self.assertRaisesRegex(ReadError, "List the acceptance checks"):
                shift = object.__new__(Development)
                shift.board = mock.Mock(bind=lambda p: (p["card"], p["lists"]))
                shift.configure(policy, self.folder)
            checkout.assert_not_called()

    def docker(self, output=b"[2]", status=0, context=b"unix:///var/run/docker.sock", left=b""):
        """Stand in for the Docker commands around the check. The check's own process is real."""
        calls = []
        def run(args, **opts):
            calls.append(args)
            return SimpleNamespace(returncode=0, stdout=context if args[1] == "context" else left)
        def start(args, **opts):
            calls.append(args)
            script = f"import sys; data=sys.stdin.buffer.read(); sys.stdout.buffer.write({output!r}); sys.exit({status})"
            return popen([sys.executable, "-c", script], **opts)
        popen = subprocess.Popen
        self.enterContext(mock.patch.object(subprocess, "run", side_effect=run))
        self.enterContext(mock.patch.object(subprocess, "Popen", side_effect=start))
        self.enterContext(mock.patch.object(checks.time, "sleep"))
        return calls

    def test_no_mount_proxy_or_expected_results_sent_to_docker(self):
        calls = self.docker()
        sent = []
        bounded = checks.bounded
        with mock.patch.object(checks, "bounded", side_effect=lambda cmd, data, limit: (
                sent.append(json.loads(data)), bounded(cmd, data, limit))[1]):
            self.adapter.applied(self.job, self.old, self.new)
        runs = [a for a in calls if a[:2] == ["docker", "run"]]
        self.assertEqual(len(runs), 2)
        for args in runs:
            for flag in ("--network=none", "--read-only", "--cap-drop=ALL", "--pull=never", "--user=65534:65534",
                         "--env=HTTP_PROXY=", "--env=https_proxy="):
                self.assertIn(flag, args)
            self.assertFalse(set(args) & {"-v", "--mount", "--volume", "--privileged", "-e"})
            self.assertIn(["docker", "rm", "-f", args[args.index("--name")+1]], calls)
        self.assertEqual([[base64.b64decode(s[0]), *s[1:]] for s in sent],
                         [[b"before", "total", [[1]]], [b"after", "total", [[1]]]])

    def test_invalid_result_and_container_failure_stop_the_run(self):
        for status, data in [(0, b"[]"), (1, b"[2]"), (0, b"{}"), (0, b"x"*200_000)]:
            with self.subTest(status=status, size=len(data)):
                calls = self.docker(data, status)
                with self.assertRaises(ReadError):
                    self.adapter.applied(self.job, self.old, self.new)
                self.assertEqual([a[:3] for a in calls][-2:], [["docker", "rm", "-f"], ["docker", "ps", "-aq"]])
        self.assertNotIn("case_report", self.job.s)

    def test_overflow_and_stall_are_stopped_while_running(self):
        for script, message in [("import os\nwhile True: os.write(1, b'x'*65536)", "too much output"),
                                ("import time; time.sleep(60)", "timed out"),
                                ("import os, time; os.close(1); time.sleep(60)", "timed out")]:
            with self.subTest(script=script), self.assertRaisesRegex(ReadError, message):
                checks.bounded([sys.executable, "-c", script], b"{}", 1)

    def test_container_is_removed_after_any_error_and_a_leftover_is_reported(self):
        calls = self.docker()
        with mock.patch.object(checks, "bounded", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            checks.run_cases("image", b"", "total", [[1]])
        self.assertEqual(calls[-2][:3], ["docker", "rm", "-f"])
        self.docker(left=b"abc\n")
        with self.assertRaisesRegex(ReadError, "Could not remove the check container harmonics-check-"):
            checks.run_cases("image", b"", "total", [[1]])

    def test_remote_docker_is_refused(self):
        for context in (b"tcp://build.example.invalid:2376", b"ssh://user@example.invalid",
                        b"npipe:////example.invalid/pipe/docker", b""):
            calls = self.docker(context=context)
            with self.assertRaisesRegex(ReadError, "local Docker"):
                checks.run_cases("image", b"", "total", [[1]])
            self.assertEqual(len(calls), 1)

    def test_coding_declaration_cannot_hide_code(self):
        hidden = b"# coding: raw_unicode_escape\ndef total(x):\n    # \\u000a    return 2\n    return 1\n"
        found = {}
        exec(compile(hidden, "module", "exec"), found)
        self.assertEqual(found["total"](1), 2)  # What a reviewer reads says 1.
        for raw in (hidden, b"\n# -*- coding: latin-1 -*-\n", b"# coding: unknown\n", b"\xef\xbb\xbf# coding: latin-1\n"):
            calls = self.docker()
            with self.assertRaisesRegex(ReadError, "must be UTF-8"):
                checks.run_cases("image", raw, "total", [[1]])
            self.assertEqual(calls, [])
        for raw in (b"x = 1\r\n", b"# coding: utf-8\n", b"# coding: utf8\n", b"\xef\xbb\xbf# coding: utf-8\n"):
            self.assertEqual(base64.b64decode(checks.module_source(raw)), raw)

    @skipUnless(os.name == "posix", "File modes need macOS or Linux")
    def test_source_keeps_its_file_mode(self):
        file = self.folder/"tool.py"
        for mode in (0o755, 0o644, 0o640):
            file.write_bytes(b"old")
            file.chmod(mode)
            dev.atomic(file, b"new", file.stat().st_mode & 0o777)
            self.assertEqual((file.read_bytes(), file.stat().st_mode & 0o777), (b"new", mode))
        dev.atomic(file, b"private")
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)

    def test_changed_revision_blocks_before_execution(self):
        self.job.checkout.snapshot.return_value = self.old
        with mock.patch.object(checks, "run_cases") as run, self.assertRaises(ReadError):
            self.adapter.applied(self.job, self.old, self.new)
        run.assert_not_called()

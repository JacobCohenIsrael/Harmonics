"""Exercise fixed CLI contracts and recovery without a subscription or board."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
from unittest import TestCase, mock
from uuid import uuid4

import clock_workers as clock
from board_connections import ReadError
from stage_flow import Handoffs, Journal

VALUES = ["02:01", "02:00", "02:00", "00:01", "00:01", "Time!"]
ROUTE = {"queue": "Queue", "trigger": "Begin", "gate": "Signoff",
         "steps": [{"worker": name, "stage": str(i)} for i, name in enumerate(clock.ACTORS)]}


def codex(values=VALUES, verdict=None):
    answer = {"values": values, **({"verdict": verdict} if verdict else {})}
    return "\n".join(map(json.dumps, [
        {"type": "thread.started", "thread_id": str(uuid4())}, {"type": "turn.started"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(answer)}},
        {"type": "turn.completed"}]))


def claude(verdict="pass"):
    return json.dumps({"type": "result", "subtype": "success", "is_error": False,
                       "permission_denials": [], "num_turns": 1, "session_id": str(uuid4()),
                       "modelUsage": {"claude-sonnet-1": {"webSearchRequests": 0}},
                       "result": json.dumps({"values": VALUES, **({"verdict": verdict} if verdict else {})})})


class WorkerTest(TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(temp) / "run.json"
        self.invoke = self.enterContext(mock.patch.object(clock, "invoke"))
        self.enterContext(mock.patch("builtins.print"))
        self.move = mock.Mock()

    def resume(self):
        return Handoffs(ROUTE, Journal(self.path, ROUTE), lambda i, reports: clock.execute(i, reports, 60))

    def request(self, flow, status, target=None):
        n = len(flow.events)
        source = flow.stages[n + 1]
        sample = flow.observe("demo", source)
        plan = dict(sample, status=status, current=source, target=target,
                    actor=clock.ACTORS[n - 1] if n else "Coordinator")
        keys = ("actor", "model", "basis", "effort", "finished", "summary")
        plan["reports"] = [{k: r[k] for k in keys} for r in sample["reports"]]
        flow.apply(sample, plan, lambda _: None, self.move)

    def assigned(self):
        flow = self.resume()
        self.request(flow, "move", "0")
        flow.observe("demo", "0")
        return flow

    def test_two_distinct_sessions_with_restart_and_redacted_dashboard(self):
        self.invoke.side_effect = [codex(), claude()]
        flow = self.assigned()
        for n in range(2):
            self.request(flow, "work")
            flow = self.resume()
            target = flow.stages[n + 3]
            self.request(flow, "move", target)
            sample = flow.observe("demo", target)
        self.assertTrue(flow.complete)
        self.assertEqual([c.args[0] for c in self.invoke.call_args_list], [0, 1])
        self.assertEqual(self.move.call_count, 3)
        self.assertNotIn("session", json.dumps(sample))
        self.assertEqual(len(sample["reports"]), 2)
        self.assertLessEqual(len(sample["reports"][0]["summary"].encode()), 120)
        self.assertEqual(flow.events[-1]["result"], "cli_pass")
        self.assertEqual(flow.state["reports"][1]["values"], VALUES)

    def test_either_provider_can_calculate_or_check(self):
        for actors, replies in ((clock.ACTORS, [codex(), claude()]),
                                (clock.ACTORS[::-1], [claude(None), codex(verdict="pass")])):
            self.invoke.reset_mock()
            self.invoke.side_effect = replies
            reports = []
            for i in range(2):
                reports.append(clock.execute(i, reports, 60, actors=actors))
            self.assertEqual(tuple(r["actor"] for r in reports), actors)
            self.assertEqual([c.args[0] for c in self.invoke.call_args_list], [clock.ACTORS.index(a) for a in actors])
            self.assertEqual([r["basis"] for r in reports],
                             ["reported" if a == "Claude CLI" else "requested" for a in actors])
        for actors in (("Codex CLI",)*2, ("Claude CLI",)*2, ("Auto", "Claude CLI"), ("Codex CLI",)):
            with self.assertRaises(ReadError):
                clock.execute(0, [], 60, actors=actors)

    def test_no_receipt_cannot_move_and_duplicate_work_cannot_rerun(self):
        flow = self.assigned()
        with self.assertRaises(ReadError):
            self.request(flow, "move", "1")
        self.invoke.return_value = codex()
        self.request(flow, "work")
        with self.assertRaises(ReadError):
            self.request(self.resume(), "work")
        self.invoke.assert_called_once()
        self.move.assert_called_once()

    def test_mismatched_public_report_cannot_move(self):
        flow = self.assigned()
        self.invoke.return_value = codex()
        self.request(flow, "work")
        sample = flow.observe("demo", "0")
        report = dict(sample["reports"][0], model="different")
        del report["result"]
        plan = dict(sample, status="move", current="0", target="1", actor=clock.ACTORS[0], reports=[report])
        with self.assertRaises(ReadError):
            flow.apply(sample, plan, lambda _: None, self.move)
        self.move.assert_called_once()

    def test_crash_mid_session_holds_on_restart(self):
        self.invoke.side_effect = subprocess.TimeoutExpired("worker", 1)
        with self.assertRaises(ReadError):
            self.request(self.assigned(), "work")
        self.assertTrue(self.resume().state["halted"])
        self.move.assert_called_once()

    def test_invalid_output_wrong_second_or_tool_use_is_rejected(self):
        for response in ["{}", codex(["invalid"]), codex().replace("agent_message", "command_execution")]:
            self.invoke.return_value = response
            with self.assertRaises(ReadError):
                clock.execute(0, [], 20)
        self.invoke.return_value = claude("fail")
        with self.assertRaises(ReadError):
            clock.execute(1, [{"actor": clock.ACTORS[0], "values": VALUES}], 20)

    def test_prompt_injection_from_candidate_is_not_forwarded(self):
        with self.assertRaises(ReadError):
            clock.execute(1, [{"actor": clock.ACTORS[0], "values": ["arbitrary"]}], 20)
        self.invoke.assert_not_called()


class IsolationTest(TestCase):
    @mock.patch.dict(os.environ, {"OPENAI_API_KEY": "dummy", "ANTHROPIC_API_KEY": "dummy", "TRELLO_TOKEN": "dummy"})
    @mock.patch("worker_cli.no_global_instructions", mock.Mock())
    @mock.patch("worker_cli.shutil.which", side_effect=lambda name: name)
    @mock.patch("worker_cli.subprocess.run")
    def test_no_shell_no_keys_and_separate_empty_directories(self, run, _which):
        run.return_value = subprocess.CompletedProcess([], 0, stdout="ok")
        for index in (0, 1):
            clock.invoke(index, "fixture", 10)
        codex_call, claude_call = run.call_args_list
        self.assertIn("read-only", codex_call.args[0])
        for option in ("shell_tool", "view_image", "agents.enabled=false", "skills.include_instructions=false",
                       'features.code_mode.excluded_tool_namespaces=["functions"]'):
            self.assertIn(option, codex_call.args[0])
        self.assertIn("--no-session-persistence", claude_call.args[0])
        self.assertEqual(claude_call.args[0][claude_call.args[0].index("--tools")+1], "")
        self.assertNotEqual(codex_call.kwargs["cwd"], claude_call.kwargs["cwd"])
        for call in run.call_args_list:
            self.assertFalse(call.kwargs.get("shell"))
            self.assertNotIn("dummy", call.kwargs["env"].values())

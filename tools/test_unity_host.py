import json
from pathlib import Path
import subprocess
import tempfile
from unittest import TestCase, mock

from board_connections import ReadError
from station_web import Panel
from standalone import Live
from unity_checks import same_test_output
from unity_host import UnityHost, PROBE


class HostTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.host = UnityHost(root,root,lambda _:None)
        self.host.cli = "unity"
        self.launch = self.enterContext(mock.patch("unity_host.subprocess.Popen"))
        self.enterContext(mock.patch("unity_host.installation", return_value=("Unity","1.2.3f1")))
        self.proc = self.launch.return_value
        self.proc.pid = 41
        self.proc.poll.return_value = None
        self.instance = dict(projectPath=str(root),pid=41,editorVersion="1.2.3f1",batchmode=True,
                             port=5010,state="ready",role="main")
        self.probe = json.dumps(dict(pid=41,gpu="Metal",batch=True)).encode()

    def test_reuse_and_cleanup_on_error(self):
        self.host.status = mock.Mock(side_effect=[[],[self.instance],[self.instance],[self.instance]])
        self.host.invoke = mock.Mock(side_effect=[self.probe,b"false",b"{}"])
        with self.assertRaisesRegex(RuntimeError,"simulated"):
            with self.host as h:
                self.assertEqual(h.ensure(), (41,5010))
                self.assertEqual(h.ensure(), (41,5010))
                raise RuntimeError("simulated")
        self.launch.assert_called_once()
        argv=self.launch.call_args.args[0]
        self.assertIn("-batchmode",argv)
        self.assertNotIn("-nographics",argv)
        self.assertNotIn("-quit",argv)
        self.host.invoke.assert_called_with("editor","quit","--format","json")
        self.proc.wait.assert_called_once()
        self.assertIsNone(self.host.child)

    def test_pending_only_while_own_process_running(self):
        raw = json.dumps(dict(errors=[dict(code="STATUS_PIPELINE_LOAD_PENDING")],data=dict(instances=[])))
        with mock.patch("unity_host.subprocess.run",return_value=subprocess.CompletedProcess([],6,raw)):
            with self.assertRaises(ReadError):
                self.host.status()
            self.host.child=self.proc
            self.assertEqual(self.host.status(),[])

    def test_never_adopt_or_close_foreign_editor(self):
        self.host.status=mock.Mock(return_value=[self.instance])
        with self.assertRaises(ReadError):
            self.host.ensure()
        self.launch.assert_not_called()
        self.host.child=self.proc
        self.host.version="1.2.3f1"
        self.host.port=5010
        self.host.invoke=mock.Mock()
        for change in (dict(pid=7),dict(batchmode=False),dict(port=5011),dict(projectPath="/other")):
            self.host.status.return_value=[dict(self.instance,**change)]
            with self.assertRaises(ReadError):
                self.host.close()
        self.host.invoke.assert_not_called()
        self.proc.kill.assert_not_called()

    def test_missing_gpu_and_dirty_shutdown(self):
        self.host.status=mock.Mock(side_effect=[[],[self.instance],[self.instance]])
        self.host.invoke=mock.Mock(side_effect=[b'{"batch":true,"gpu":"Null","pid":41}',b"true"])
        with self.assertRaises(ReadError):
            self.host.ensure()
        with self.assertRaises(ReadError):
            self.host.close()
        self.assertFalse(any(c.args[0]=="editor" for c in self.host.invoke.call_args_list))

    def test_visible_editor_is_never_automatically_closed(self):
        self.host.status=mock.Mock(return_value=[])
        with self.host:
            self.assertEqual(self.host.playtest(),41)
        self.assertNotIn("-batchmode",self.launch.call_args.args[0])
        self.proc.wait.assert_not_called()
        self.proc.kill.assert_not_called()

    def test_startup_retries_only_discovery_and_probe(self):
        def reply(code, **data):
            return subprocess.CompletedProcess([], code, json.dumps(dict(success=code==0,data=data)), b"private text")
        ready = reply(0,instances=[self.instance])
        pending = reply(1,instances=[],partial=True)
        self.host.invoke = mock.Mock(side_effect=[subprocess.CalledProcessError(6,"probe"), self.probe, b"ok"])
        with mock.patch("unity_host.time.sleep"), mock.patch("unity_host.subprocess.run",side_effect=[
                reply(0,instances=[]), subprocess.TimeoutExpired("status",15), pending,
                subprocess.CompletedProcess([], 6, b""), reply(0,instances=[dict(pid=41)]),
                reply(0,partial=True,instances=[self.instance]), ready, ready]):
            self.assertEqual(self.host.command("test","run"), b"ok")
        self.assertEqual([c.args[0] for c in self.host.invoke.call_args_list],["script","script","test"])
        raw=(self.host.folder/"unity-handshake.jsonl").read_text()
        self.assertNotIn("private text",raw)
        rows=[json.loads(s) for s in raw.splitlines()]
        self.assertEqual(rows[-1]["event"],"ready")
        self.assertEqual(rows[-1]["gpu"],"Metal")
        self.assertTrue(any(r.get("partial") for r in rows))
        self.assertTrue(any(r["event"]=="probe retry" for r in rows))

    def test_not_ready_with_matching_starting_instance_waits_for_ready(self):
        # Pipeline can enumerate the main batch Editor before its command endpoint is ready.
        def result(code, state):
            errors=[dict(code="STATUS_NOT_READY")] if code else []
            return subprocess.CompletedProcess([],code,json.dumps(dict(success=not code,errors=errors,
                data=dict(instances=[dict(self.instance,state=state)],partial=False))))
        self.host.child=self.proc
        self.host.version="1.2.3f1"
        self.host.invoke=mock.Mock(return_value=self.probe)
        with mock.patch("unity_host.time.sleep") as wait, mock.patch("unity_host.subprocess.run",
                side_effect=[result(6,"starting"),result(0,"ready")]):
            self.assertEqual(self.host.ensure(),(41,5010))
        wait.assert_called_once()
        self.host.invoke.assert_called_once()
        self.assertIn("STATUS_NOT_READY",(self.host.folder/"unity-handshake.jsonl").read_text())

    def test_partial_foreign_instance_fails_closed(self):
        self.host.child=self.proc
        self.host.version="1.2.3f1"
        for instance in (dict(pid=72),dict(self.instance,batchmode=False),dict(self.instance,role="worker")):
            raw=json.dumps(dict(data=dict(instances=[instance],partial=True)))
            with mock.patch("unity_host.subprocess.run",return_value=subprocess.CompletedProcess([],6,raw)):
                with self.assertRaises(ReadError):
                    self.host.status()

    def test_startup_timeout_never_invokes_work(self):
        self.host.child=self.proc
        self.host.status=mock.Mock(return_value=[])
        self.host.invoke=mock.Mock()
        with mock.patch("unity_host.time.monotonic",side_effect=[0,241,242]):
            with self.assertRaisesRegex(ReadError,"unity-handshake"):
                self.host.command("test","run")
        self.host.invoke.assert_not_called()


class ManualTests(TestCase):
    def test_playtest_action_is_separate_from_approvals(self):
        p = Panel({})
        req = dict(nonce="one",binding="input",open_playtest=True)
        for kind,allowed in [("patch",True),("draft",False),("normal",True),("start",True)]:
            p.update(mode="waiting",gate=dict(kind=kind,nonce="one",binding="input"),can_playtest=allowed)
            with self.assertRaises(ReadError):
                p.decide(req)
        for kind in ("draft","play"):
            p.answer=None
            p.update(mode="waiting",gate=dict(kind=kind,nonce="one",binding="input"),can_playtest=True)
            with self.assertRaises(ReadError):
                p.decide(dict(req,checks={}))
            p.decide(req)
            self.assertEqual(p.answer,req)
            with self.assertRaises(ReadError):
                p.decide(req)

    def test_launch_prompts_again_and_does_not_publish(self):
        job=mock.Mock(s={"reviewed":True})
        job.ui.ask.side_effect=[{"open_playtest":True},{"nonce":"fresh"}]
        job.host.playtest.return_value=71
        self.assertEqual(Live.human_gate(job,lambda:True,"question"),{"nonce":"fresh"})
        self.assertEqual(job.s["playtest_pid"],71)
        self.assertEqual(job.ui.ask.call_count,2)
        job.pr.publish.assert_not_called()

    def test_new_or_missing_console_errors_do_not_match(self):
        previous=dict(session="id",entries=[dict(seq=1)],groundTruth=dict(consoleErrors=1),reset=False,dropped=False)
        self.assertTrue(same_test_output(previous,previous))
        for change in [dict(entries=[dict(seq=2)]),dict(session="new"),dict(reset=True),
                       dict(dropped=True),dict(groundTruth=dict(consoleErrors=2))]:
            self.assertFalse(same_test_output(previous,dict(previous,**change)))

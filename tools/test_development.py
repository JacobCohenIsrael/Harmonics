"""Exercise real linked worktrees, isolated model contracts and authorization failures."""
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
from unittest import TestCase, mock
from uuid import uuid4
import zlib

from trello_board import TrelloBoard
from board_connections import ReadError
import development as dev
import development_shift as host
import unity_evidence
from stage_flow import Journal


def image(color):
    def chunk(tag, b):
        return struct.pack(">I",len(b)) + tag + b + struct.pack(">I",zlib.crc32(tag+b))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR",struct.pack(">IIBBBBB",32,32,8,2,0,0,0)) +
            chunk(b"IDAT", zlib.compress((b"\0"+bytes(color)*32)*32)) + chunk(b"IEND", b""))


FILE = "Assets/Example.cs"
EDIT = {"edits": [{"file": FILE, "old": "One", "new": "Two"}]}
SOURCE = {FILE: b"\xef\xbb\xbfclass One {}\r\n", "guide.md": b"guide"}
XML = '<test-run result="Passed"><test-case result="Passed" fullname="Example"/></test-run>'


def checkout(folder):
    repo, tree = folder/"repo", folder/"slot"
    repo.mkdir()
    dev.git(repo, "init", "-q")
    (repo/"Assets").mkdir()
    for path, data in SOURCE.items():
        (repo/path).write_bytes(data)
    dev.git(repo, "add", ".")
    dev.git(repo, "-c", "user.name=Local", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
    dev.git(repo, "worktree", "add", "-q", "-b", "task", str(tree))
    return dict(worktree=str(tree), repository=str(repo), files=[FILE], context=["guide.md"],
                branch="task", base=dev.git(tree, "rev-parse", "HEAD"), tests=["Example"])


class DevelopmentTests(TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_linked_worktree_only_and_precise_write(self):
        policy = checkout(self.tmp)
        w = dev.Checkout(policy)
        before = w.baseline()
        updated, _ = dev.propose(before, w.files, EDIT)
        w.apply(before, updated)
        self.assertEqual(w.snapshot(), updated)
        self.assertIn(b"class Two", updated[FILE])
        self.assertEqual((self.tmp/"repo"/FILE).read_bytes(), SOURCE[FILE])
        with self.assertRaises(ReadError):
            w.apply(before, updated)
        with self.assertRaises(ReadError):
            dev.Checkout(dict(policy, branch="different")).snapshot()
        (w.root/"guide.md").write_bytes(b"changed")
        with self.assertRaises(ReadError):
            w.snapshot()

    def test_replacements_preserve_encoding_and_reject_escape(self):
        actual, patch = dev.propose(SOURCE, [FILE], EDIT)
        self.assertEqual(actual[FILE], b"\xef\xbb\xbfclass Two {}\r\n")
        self.assertIn("+class Two", patch)
        for path in ("guide.md", "../evil.cs", "a\\b.cs", ".git/config", "C:/test.cs"):
            with self.assertRaises(ReadError):
                dev.propose(SOURCE, [FILE], {"edits":[dict(EDIT["edits"][0], file=path)]})
        for change in (dict(old=""), dict(old="missing"), dict(shell="run")):
            with self.assertRaises(ReadError):
                dev.propose(SOURCE, [FILE], {"edits":[dict(EDIT["edits"][0], **change)]})

    def test_approvals_are_bound_and_do_not_replay(self):
        j = Journal(self.tmp/"run.json", "x")
        key = host.grant_key("one", {}, j.state, "apply", {"diff":"a"})
        for other in (host.grant_key("two", {}, j.state, "apply", {"diff":"a"}),
                      host.grant_key("one", {}, j.state, "review", {"diff":"a"}),
                      host.grant_key("one", {}, j.state, "apply", {"diff":"b"})):
            with self.assertRaises(ReadError):
                host.consume(j, "apply", key, other)
        host.consume(j, "apply", key, key)
        with self.assertRaises(ReadError):
            host.consume(Journal(j.path,"x"), "apply", key, key)
        with self.assertRaises(ReadError):
            Journal(j.path, "changed")
        self.assertLess(host.deadline("2000-01-01T00:00:00Z"), 0)

    def test_board_fields_are_never_prompts(self):
        p = dict(files=[FILE], brief="trusted", title="ATTACK", description="ATTACK")
        self.assertNotIn("ATTACK", json.dumps(dev.request(p,SOURCE)))

    def test_requires_pair_and_exact_tests(self):
        p = {"tests":["Example"]}
        (self.tmp/"before.png").write_bytes(image([0,0,0]))
        (self.tmp/"after.png").write_bytes(image([0,0,0]))
        (self.tmp/"tests.xml").write_text(XML)
        with self.assertRaises(ReadError):
            unity_evidence.evidence(self.tmp,p)
        (self.tmp/"after.png").write_bytes(image([255,0,0]))
        self.assertEqual(unity_evidence.evidence(self.tmp,p)["tests"]["count"], 1)
        with self.assertRaises(ReadError):
            unity_evidence.evidence(self.tmp,{"tests":["Missing"]})
        (self.tmp/"tests.xml").write_text(XML.replace("Passed","Failed"))
        with self.assertRaises(ReadError):
            unity_evidence.evidence(self.tmp,p)

    def test_pipeline_evidence_rejects_wrong_test_and_failed_case(self):
        path = self.tmp/"tests.json"
        case = dict(fullName="A",status="Passed")
        path.write_text(json.dumps(case))
        self.assertEqual(unity_evidence.passed(path, ["A"])["count"], 1)
        with self.assertRaises(ReadError):
            unity_evidence.passed(path, ["B"])
        path.write_text(json.dumps(case)+"\n"+json.dumps(dict(fullName="B",status="Failed")))
        with self.assertRaises(ReadError):
            unity_evidence.passed(path, ["A"])

    def test_expiry_and_local_revocation(self):
        job = object.__new__(host.Development)
        job.folder = self.tmp
        job.stop = self.tmp/"stop"
        job.name = "demo"
        job.s = dict(halted=False)
        job.p = dict(issued="2020-01-01T00:00:00Z",expires="2020-01-01T00:05:00Z")
        with self.assertRaisesRegex(ReadError,"expired"):
            job.allowed()
        job.p["expires"] = "2100-01-01T00:00:00Z"
        (job.folder/"revoked").touch()
        with self.assertRaisesRegex(ReadError,"revoked"):
            job.allowed()

    def test_provider_mismatch_cannot_fall_back(self):
        result = dict(type="result",subtype="success",is_error=False,permission_denials=[],num_turns=1,
                      modelUsage={"different-model":{"webSearchRequests":0}},result="{}",session_id=str(uuid4()))
        with mock.patch("worker_cli.invoke",return_value=json.dumps(result)):
            with self.assertRaises(ReadError):
                dev.session("claude",dict(model="expected-model",effort="medium"),{},1)

    def test_lifecycle_codex_then_claude(self):
        self.lifecycle(["codex", "claude"], "cross-provider", steps=["Codex CLI", "Claude CLI"],
                       codex=dict(model="first",effort="medium"),claude=dict(model="second",effort="medium"))

    def test_lifecycle_claude_then_codex(self):
        self.lifecycle(["claude", "codex"], "cross-provider", steps=["Claude CLI", "Auto"],
                       codex=dict(model="first",effort="medium"),claude=dict(model="second",effort="medium"))

    def test_lifecycle_two_models_from_one_provider(self):
        self.lifecycle(["claude", "claude"], "cross-model", steps=["large", "Auto"], profiles=[
            dict(name=n,provider="claude",model="model-"+n,effort="medium") for n in ("large", "small")])

    def lifecycle(self, providers, relation, steps, **workers):
        p = checkout(self.tmp)
        names = ["Backlog", "Ready", "Develop", "Review", "Test"]
        route = dict(queue=names[0], trigger=names[1], gate=names[4],
                     steps=[dict(stage=names[2], worker=steps[0]),dict(stage=names[3], worker=steps[1])])
        now = datetime.now(timezone.utc)
        p.update(workers,
                 project="demo",workspace="a"*24,board="b"*24,card="c"*24,
                 route=route,lists={k:str(i)*24 for i,k in enumerate(names)}, title="Title",description="Details",
                 issued=now.isoformat(),expires=(now+timedelta(minutes=15)).isoformat(),brief="edit",capture="sample")
        scope = p["board"],p["workspace"]
        board=TrelloBoard(dict(board_id=scope[0],workspace_id=scope[1]),"mcp")
        for target, value in (("development_shift.private_file",p),("project.load_project",board),
                              ("trello_read.running_scope",scope)):
            self.enterContext(mock.patch(target,return_value=value))
        self.enterContext(mock.patch("project.HOME",self.tmp))
        self.enterContext(mock.patch("trello_read.deliver"))
        self.enterContext(mock.patch("builtins.print"))
        current = [1]
        def snapshot(self):
            return dict(id=p["board"],name="Board",stages=[dict(id=v,name=k) for k,v in p["lists"].items()],
                        tickets=[dict(id=p["card"],title="Title",stage=str(current[0])*24,identifier="Ticket01")])
        def plan(sample, stop):
            n = current[0]
            work = len(sample["reports"]) < n-1
            state = "human" if n == 4 else "work" if work else "move"
            reports = [{k:v for k,v in x.items() if k!="result"} for x in sample["reports"]]
            return dict(sample,status=state,current=names[n],target=names[n+1] if state=="move" else None,
                        actor=["","Coordinator",*(s["worker"] for s in sample["steps"]),"Human"][n],reports=reports)
        self.enterContext(mock.patch.object(host.Development,"fetch",snapshot))
        self.enterContext(mock.patch("development_shift.decision_for",side_effect=plan))
        self.enterContext(mock.patch.object(host.BoardJob, "move", lambda _, t: current.__setitem__(0,names.index(t))))
        called = []
        def call(self, worker, task):
            called.append(worker)
            return dict(actor=worker["actor"],session=str(uuid4()),model=worker["model"],basis="reported",effort="medium",finished=now.isoformat()), (
                EDIT if len(called)==1 else dict(verdict="pass",findings=[]))
        self.enterContext(mock.patch.object(host.Development,"call",call))
        def build():
            return host.Development("fixture",self.tmp/"stop")
        h=build()
        def read(args):
            return dict(id=board.ari("card",p["card"]),listId=board.ari("list",str(current[0])*24),boardId=board.ari("board",p["board"]),
                        name="Title",description="Details",closed=False,complete=False,comments=[])
        transport=self.enterContext(mock.patch("trello_board.codex_apps"))
        transport.return_value.__enter__.return_value=read
        (h.folder/"baseline.xml").write_text(XML)
        (h.folder/"before.png").write_bytes(image([11,22,33]))
        def run(op):
            worker=build()
            key=host.grant_key(worker.name,p,worker.s,op,worker.inputs(op))
            worker.execute(op,key)
        transport.return_value.__enter__.return_value=lambda args:dict(read(args),description="edited")
        with self.assertRaises(ReadError):
            run("implement")
        transport.return_value.__enter__.return_value=read
        current[0] = 0
        before = h.inputs("implement", queue=True)
        current[0] = 1
        self.assertEqual(before, h.inputs("implement"))
        run("implement")
        self.assertEqual(current[0],2)
        run("apply")
        time_ns=build().s["applied"]+1_000_000
        for file, data in [("tests.xml",XML.encode()),("after.png",image([222,111,12]))]:
            (h.folder/file).write_bytes(data)
            os.utime(h.folder/file,ns=(time_ns,time_ns))
        run("review")
        self.assertEqual(current[0],3)
        (h.folder/"after.png").write_bytes(image([1,1,1]))
        with self.assertRaises(ReadError):
            run("handoff")
        (h.folder/"after.png").write_bytes(image([222,111,12]))
        os.utime(h.folder/"after.png",ns=(time_ns,time_ns))
        run("handoff")
        self.assertEqual(current[0],4)
        self.assertTrue(build().flow.complete)
        self.assertEqual([w["provider"] for w in called], providers)
        self.assertNotEqual(called[0]["model"], called[1]["model"])
        self.assertEqual(build().s["reports"][1]["independence"], relation)
        self.assertIn(relation.capitalize(), build().s["reports"][1]["summary"])
        # A stored review by the implementation model stops the next start.
        job = build()
        job.s["reports"][1].update(model=job.s["implementation"]["model"])
        job.j.save()
        with self.assertRaisesRegex(ReadError, "two different models"):
            build()

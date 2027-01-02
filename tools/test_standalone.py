"""End-to-end native host test, using a disposable linked worktree and loopback HTTP."""
import socket
import base64
from datetime import datetime, timedelta, timezone
import verification_renewal as renewal
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from unittest import TestCase, mock

from board_connections import ReadError
import development as dev
import development_shift as host
import project
import project_checks
from standalone import operate, scope
import board_fixture
from trello_board import TrelloBoard
from station_web import Dashboard, Panel
from test_development import checkout, EDIT, image
from unity_checks import compilation_status


def start_server(test, ui):
    srv = Dashboard(0, ui)
    test.addCleanup(srv.server_close)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    test.addCleanup(srv.shutdown)
    return srv


def http(srv, route, data=None, token=None, origin=None, extra=None):
    conn = HTTPConnection("127.0.0.1", srv.server_port, timeout=3)
    try:
        hdr = {"Authorization":"Bearer "+(token or srv.token), "Origin":origin or srv.origin,
               "Content-Type":"application/json"}
        hdr.update(extra or {})
        conn.request("GET" if data is None else "POST", route,
                     body=json.dumps(data) if data is not None else None, headers=hdr)
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


class CompileStatusTests(TestCase):
    clean = dict(status="up_to_date", failed=False, compilationFailed=False, errors=[])

    def test_both_clean_terminal_statuses(self):
        for status in ("completed", "up_to_date"):
            self.assertEqual(compilation_status(dict(self.clean, status=status)), status)

    def test_short_receipt_needs_fresh_clean_editor(self):
        brief = {"status":"up_to_date"}
        ground = dict(compilationFailed=False, compiling=False, seeded=True,
                      consoleErrors=0, consoleWarnings=1, ageMs=44)
        self.assertEqual(compilation_status(brief, ground), "up_to_date")
        for bad in (None, {}, dict(ground, ageMs=5001), dict(ground, ageMs=-1),
                    dict(ground, compilationFailed=True), dict(ground, compiling=True),
                    dict(ground, seeded=False), dict(ground, consoleErrors=1),dict(ground, consoleErrors=False)):
            with self.subTest(sample=bad), self.assertRaises(ReadError):
                compilation_status(brief,bad)
        for bad in (dict(brief, failed=True), dict(brief,errors=[]), {"status":"completed"}):
            with self.assertRaises(ReadError):
                compilation_status(bad,ground)

    def test_block_incomplete_and_unsafe_receipts(self):
        for status in ("idle", "triggered", "compiling", "reloading", "superseded", "unknown", None):
            with self.subTest(status=status), self.assertRaises(ReadError):
                compilation_status(dict(self.clean, status=status))
        for status in ("completed", "up_to_date"):
            for field, value in (("failed", True), ("compilationFailed", True), ("errors", ["error"]),
                                 ("failed", 0), ("errors", None)):
                receipt = dict(self.clean, status=status)
                receipt[field] = value
                with self.subTest(receipt=receipt), self.assertRaises(ReadError):
                    compilation_status(receipt)
        for field in self.clean:
            with self.assertRaises(ReadError):
                compilation_status({k:v for k,v in self.clean.items() if k != field})


class DashboardTests(TestCase):
    def test_origin_replay_and_platform_verdict(self):
        ui = Panel(dict(acceptance=[dict(id="editor"), dict(id="device")]))
        srv = start_server(self, ui)
        self.assertEqual(http(srv, "/state", token="wrong")[0], 403)
        self.assertEqual(http(srv, "/state", extra={"Host":"other"})[0], 403)
        for path in ("/", "/app.css", "/app.js"):
            self.assertEqual(http(srv, path)[0], 200)
        self.assertEqual(http(srv, "/../station_web.py")[0], 404)
        t = threading.Thread(target=ui.ask, args=("Test","Pass","details","scope","play"), daemon=True)
        t.start()
        for _ in range(100):
            gate = json.loads(http(srv, "/state")[1])["gate"]
            if gate:
                break
        decision = dict(binding="scope", nonce=gate["nonce"])
        self.assertEqual(http(srv,"/decision",decision)[0],409)
        for checks in ({}, dict(editor="passed"), dict(editor="passed",device="pending"),
                       dict(editor="passed",device="passed",other="passed"), ["editor","device"]):
            self.assertEqual(http(srv,"/decision",dict(decision,checks=checks))[0],409)
        decision.update(checks=dict(editor="passed", device="waived"))
        self.assertEqual(http(srv,"/decision",decision,origin="https://other.test")[0],403)
        self.assertEqual(http(srv,"/decision",dict(decision,command="other"))[0],409)
        self.assertEqual(http(srv,"/decision",dict(decision,binding="tampered"))[0],409)
        self.assertEqual(http(srv,"/decision",decision)[0],204)
        self.assertEqual(http(srv,"/decision",decision)[0],409)
        t.join(1)
        self.assertFalse(t.is_alive())

    def test_refused_request_still_gets_its_answer(self):
        """Closing with an unread body resets the connection, and the browser loses the reply."""
        srv = start_server(self, Panel({}))
        for length, code in ((1500, b"403"), (5000, b"409")):
            with self.subTest(length=length), socket.create_connection(("127.0.0.1", srv.server_port), timeout=5) as conn:
                origin = "https://other.test" if code == b"403" else srv.origin
                conn.sendall((f"POST /decision HTTP/1.1\r\nHost: {srv.authority}\r\nOrigin: {origin}\r\n"
                              f"Authorization: Bearer {srv.token}\r\nContent-Type: application/json\r\n"
                              f"Content-Length: {length}\r\n\r\n").encode())
                time.sleep(.2)
                conn.sendall(b"x" * length)
                time.sleep(.2)
                self.assertIn(code, conn.recv(4096).split(b"\r\n")[0])

    def test_expiry_and_stop(self):
        p=Panel({})
        p.data["mode"]="working"
        p.stop.set()
        with self.assertRaisesRegex(ReadError, "shutting down"):
            p.decide({"open_playtest":True})
        p.decide({"stop":True})
        self.assertTrue(p.revoked.is_set())
        with self.assertRaises(ReadError):
            p.check()
        p=Panel({})
        p.deadline=time.time()-1
        with self.assertRaises(ReadError):
            p.ask("Test","Pass","details","scope")


class StationTests(TestCase):
    def test_only_operator_stop_revokes_an_existing_shift(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(project, "HOME", home))
        self.enterContext(mock.patch("standalone.traceback.print_tb"))
        (home/"development").mkdir()
        for explicit, mode in [(False, "interrupted"), (True, "stopped")]:
            ui = Panel({})
            name = mode
            expiry = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
            (home/"development"/(name+".json")).write_text(json.dumps({"expires": expiry}))
            if explicit:
                ui.update(mode="working")
                ui.decide({"stop": True})
            else:
                ui.stop.set()
            operate(name, {"job": {}}, ui)
            self.assertEqual(ui.data["mode"], mode)
            self.assertEqual((home/"evidence"/name/"revoked").exists(), explicit)

    def test_real_http_shift_and_local_git(self):
        self.exercise(False)

    def test_design_http_shift_preserves_unrelated_asset(self):
        self.exercise(True)

    def test_renew_after_failed_verification_does_not_repeat_work(self):
        self.exercise(True, interrupt=True)

    def test_sync_changed_context_asks_for_fresh_review_and_draft(self):
        self.exercise(True,upstream="guide.md")

    def test_sync_unrelated_docs_retains_review_but_refreshes_draft(self):
        self.exercise(False,upstream="other.md")

    def test_automatic_fresh_review_to_draft(self):
        self.exercise(True,upstream="guide.md",auto=True)

    def test_automatic_delivery_blocks_findings(self):
        self.exercise(True,auto=True,changes=True)

    def test_reversed_workers_through_automatic_review_and_draft(self):
        self.exercise(False, auto=True, reverse=True)

    def test_python_job_uses_the_same_station(self):
        self.exercise(False, python=True)

    def test_python_job_repeats_cases_and_review_on_a_new_base(self):
        self.exercise(False, python=True, upstream="guide.md")

    def test_python_job_keeps_its_review_after_unrelated_docs(self):
        self.exercise(False, python=True, upstream="other.md")

    def test_python_job_runs_on_a_second_board_provider(self):
        self.exercise(False, python=True, synthetic=True)

    def exercise(self, design, interrupt=False, upstream=None, auto=False, changes=False, reverse=False, python=False,
                 synthetic=False):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        p = checkout(home)
        root = Path(p["worktree"])
        dev.git(root,"config","user.name","Local")
        dev.git(root,"config","user.email","fixture@example.org")
        names = ["Backlog","Ready","Develop","Review","Test","Ready to Merge"]
        route = dict(queue=names[0],trigger=names[1],gate=names[4],
                     steps=[dict(stage=names[2],worker="Codex CLI"),dict(stage=names[3],worker="Claude CLI")])
        if reverse:
            route["steps"][0]["worker"] = "Claude CLI"
            route["steps"][1]["worker"] = "Auto"
        p.update(project="demo",workspace="a"*24,board="b"*24,card="c"*24,route=route,
                 lists={k:str(i)*24 for i,k in enumerate(names[:5])},title="Title",description="Details",
                 brief="edit",capture="sample",port=5000,pipeline=True,tests=["Example.method"],
                 codex=dict(model="example",effort="medium"),claude=dict(model="reviewer",effort="medium"))
        target_file, edit = "Assets/Example.cs", EDIT
        results = dict(editor="passed",device="waived")
        verdict = "Editor passed. I waive Android for this revision."
        artifacts = ("before.png","after.png")
        if python:
            # No engine, images or platform defaults. The same station runs the whole job.
            target_file = "app/pages.py"
            edit = dict(edits=[dict(file=target_file,old="total // size",new="(total + size - 1) // size")])
            (root/"app").mkdir()
            (root/target_file).write_bytes(b"def pages(total, size):\n    return total // size\n")
            dev.git(root,"add",".")
            dev.git(root,"commit","-qm","sample module")
            for key in ("tests","pipeline","capture","port"):
                del p[key]
            p.update(base=dev.git(root,"rev-parse","HEAD"),files=[target_file],
                     verification=dict(kind="python-cases",image="sha256:"+"0"*64,function="pages",
                                       cases=[dict(args=[9,8],expected=2),dict(args=[8,8],expected=1)]),
                     acceptance=[dict(id="browser",label="Desktop browser",words=["browser"]),
                                 dict(id="cli",label="Command line",words=["command line"])])
            results = dict(browser="passed",cli="waived")
            verdict = "Browser passed. I waive the command line for this revision."
            artifacts = ("comparison.md",)
            runs = []
            def run_cases(image_id,source,function,inputs):
                project_checks.module_source(source)  # The container takes the exact file bytes.
                runs.append(source)
                module = {}
                exec(source,module)
                return [module[function](*args) for args in inputs]
            self.enterContext(mock.patch("project_checks.run_cases",side_effect=run_cases))
            self.enterContext(mock.patch("unity_host.UnityHost.__init__",side_effect=AssertionError("No Editor")))
        if synthetic:
            # The same station on a provider with other IDs, links and transition-style moves.
            for key in ("workspace","board","card","lists"):
                del p[key]
            p.update(scope=dict(site="tickets.example.org",plan="PLAN"),ticket="PLAN-7",
                     stages={k:board_fixture.status(k) for k in names[:5]})
        if design:
            asset = "Assets/View.prefab"
            other = "Assets/Font.asset"
            (root/asset).write_bytes(b"--- !u!114 &1\n  m_Color: old\n")
            (root/other).write_bytes(b"unrelated")
            dev.git(root,"add","--",asset,other)
            dev.git(root,"commit","-qm","sample assets")
            (root/other).write_bytes(b"preserved")
            p.update(base=dev.git(root,"rev-parse","HEAD"),files=[asset])
            ref = home/"evidence"/"study"
            ref.mkdir(parents=True)
            refs = {}
            for k in ("A0","A1","original0","original1"):
                img = image([20,ord(k[0]),int(k[-1])])
                (ref/(k+".png")).write_bytes(img)
                refs[k] = dev.digest(img)
            selected = dict(size=42,ink="112233",panel="EEEEEE",bold=True,sprite="sample")
            p["design"]=dict(approved=dict(slot="A",name="Sample",images=refs,values=selected,files={}),
                             original=dict(selected,size=40),study="study",writer=dev.digest(b"writer"),
                             properties={"1":["m_Color"]},preserve={other:dev.digest(b"preserved")})
            self.enterContext(mock.patch("design_handoff.selected",return_value=p["design"]["approved"]))
            study = self.enterContext(mock.patch("design_handoff.Study")).return_value
            study.author.return_value = dict(actor="Codex CLI",model="example")
        info = dict(job=p,filter="Example",destination=names[5],list_id="5"*24,card_url="https://trello.com/c/ABcd1234",
                    repo="org/game",base_branch="target",human="Tester",board_name="Test board",
                    pid=7,station="Local",title="Sample",summary="Test",hashes=dev.hashes(dev.Checkout(p).baseline()))
        if python:
            del info["filter"], info["pid"]
        if synthetic:
            del info["list_id"], info["card_url"]
            info.update(stage_id=board_fixture.status(names[5]),ticket_url=board_fixture.LINK)
        folder = home/"evidence"/"fixture"
        folder.mkdir(parents=True)
        if design:
            (folder/"apply.cs").write_bytes(b"writer")
        for label in () if python else ("before","after"):
            (folder/(label+".cs")).write_bytes(label.encode())
            info[label]=dev.digest(label.encode())
            info[label+"_text"]=label
        (home/"stations").mkdir()
        (home/"stations"/"fixture.json").write_text(json.dumps(info))
        self.enterContext(mock.patch("project.HOME",home))
        if synthetic:
            service=board_fixture.Service()
            board=board_fixture.TransitionBoard(service)
        else:
            board=TrelloBoard(dict(board_id=p["board"],workspace_id=p["workspace"]),"mcp")
            self.enterContext(mock.patch("trello_read.running_scope",return_value=(p["board"],p["workspace"])))
        self.enterContext(mock.patch("project.load_project",return_value=board))
        self.enterContext(mock.patch("trello_read.deliver"))
        current=[1]
        def snapshot(self):
            return dict(id=p["board"],name="Board",stages=[dict(id=str(i)*24,name=k) for i,k in enumerate(names)],
                        tickets=[dict(id=p["card"],title="Title",stage=str(current[0])*24,identifier="ABcd1234")])
        def plan(sample, stop):
            n=current[0]
            work=len(sample["reports"]) < n-1
            status="human" if n==4 else "work" if work else "move"
            if "feedback" in sample:
                status="approve" if n==4 else "accepted"
            reports=[{k:v for k,v in x.items() if k!="result"} for x in sample["reports"]]
            return dict(sample,status=status,current=names[n],target=names[n+1] if status in ("move","approve") else None,
                        actor=["","Coordinator",*(x["worker"] for x in sample["steps"]),"Human",""][n],reports=reports)
        if not synthetic:
            self.enterContext(mock.patch.object(host.Development,"fetch",snapshot))
        for module in ("development_shift","development_accept"):
            self.enterContext(mock.patch(module+".decision_for",side_effect=plan))
        notes=[]
        actor="ari:cloud:trello::user/"+"a"*24
        def move(job,target):
            if target==names[4]:
                assert len(notes)==1 and pr.get("draft") and job.s["delivery"]["id"]=="posted"
                notes.append(dict(id="tested",date="2026-01-01T10:01:00Z",author={"id":actor},
                                  text=verdict))
            if target == names[5]:
                assert pr["draft"] is False and job.s["review_ready"]["confirmed"]
            current[0]=names.index(target)
        def post(job,text):
            assert current[0]==3 and pr["draft"] and not notes and "Draft PR #8" in text
            assert all("/"+name in text for name in artifacts)
            if python:
                assert not any(word in text for word in ("Editor","Android","Unity",".png"))
                assert "Desktop browser and Command line" in text
            notes.append(dict(id="posted",date="2026-01-01T09:59:59Z",author={"id":actor},text=text))
        def arrived(stage):
            current[0]=names.index(stage)
            if stage==names[4]:
                assert pr["draft"] and len(service.comments)==1
                service.say(board_fixture.MEMBER,verdict)
            if stage==names[5]:
                assert pr["draft"] is False
        def read(self,source):
            assert source==names[current[0]]
            return {"url":info["card_url"],"complete":False,"comments":list(notes),"more_comments":False}
        if synthetic:
            # Nothing of the board is replaced. Every read, comment, move and history check is the real one.
            service.after=arrived
            notes=service.comments
        else:
            self.enterContext(mock.patch.object(TrelloBoard,"member",return_value=actor))
            self.enterContext(mock.patch("playtest_handoff.post",side_effect=post))
            self.enterContext(mock.patch.object(host.BoardJob,"move",move))
            self.enterContext(mock.patch.object(host.BoardJob,"gate_entry",return_value={"id":"entry","date":"2026-01-01T10:00:00Z"}))
            self.enterContext(mock.patch.object(host.BoardJob,"validate",read))
        calls=[]
        def session(provider, *args):
            calls.append(provider)
            name="Codex CLI" if provider=="codex" else "Claude CLI"
            return dict(actor=name,session=f"fixture-{len(calls)}",model=p[provider]["model"],basis="reported",effort="medium",
                        finished=datetime.now(timezone.utc).isoformat()), (
                        (dict(apply=selected) if design else edit) if provider==("claude" if reverse else "codex") else (dict(verdict="changes",findings=["needs changes"]) if changes else dict(verdict="pass",findings=[])))
        self.enterContext(mock.patch("development.session",side_effect=session))
        def fake_editor(job, opts,*args):
            if interrupt and current[0]==2 and job.s.get("applied") and not job.s.get("renewals"):
                raise ReadError("simulated discovery timeout")
            if "writer" in args:
                calls.append("save")
                (root/asset).write_bytes(b"--- !u!114 &1\n  m_Color: new\n")
                return b"true"
            if "--code" in args:
                return b"false"
            if "recompile" in args:
                status = "up_to_date" if current[0] == 1 else "completed"
                return json.dumps(dict(CompileStatusTests.clean, status=status)).encode()
            if "test" in args:
                return b'{"status":"Passed","fullName":"Example.method"}'
            label=Path(args[args.index("--file")+1]).stem
            (folder/(label+".png")).write_bytes(image([11,22,0 if label=="before" else 255]))
            if design:
                style = p["design"]["original"] if label=="before" else selected
                for n in (0,1):
                    name = ("original" if label=="before" else "A")+str(n)+".png"
                    (folder/(label+str(n)+".png")).write_bytes((ref/name).read_bytes())
                return json.dumps([dict(style,key=n,lines=1,clipped=False,hidden=True,pointSize=style["size"])
                                   for n in (0,1)]).encode()
            return (label+" lines=1 truncated=False").encode()
        self.enterContext(mock.patch("unity_checks.editor",side_effect=fake_editor))
        self.enterContext(mock.patch("design_handoff.editor",side_effect=fake_editor))
        bare = home/"remote.git"
        dev.git(home,"init","-q","--bare",str(bare))
        dev.git(root,"remote","add","origin",str(bare))
        target=[p["base"]]
        if upstream:
            repo=Path(p["repository"])
            dev.git(root,"push","-q","origin","HEAD:refs/heads/target")
            dev.git(repo,"checkout","-q","-b","release",p["base"])
            (repo/upstream).write_bytes(b"updated task guidelines")
            dev.git(repo,"add",upstream)
            dev.git(repo,"-c","user.name=Test","-c","user.email=local@example.org","commit","-qm","release")
            def head(draft):
                return dev.git(root,"ls-remote","origin","refs/heads/target").split()[0]
            self.enterContext(mock.patch("pilot_pr.Draft.release_head",head))
        else:
            self.enterContext(mock.patch("pilot_pr.Draft.remote"))
        original=subprocess.run
        pr={}
        def api(self,route="",body=None):
            if route.startswith("/contents"):
                path,ref = route[len("/contents/"):].split("?ref=")
                return dict(content=base64.b64encode(original(["git","-C",str(root),"cat-file","blob",ref+":"+path],
                                                              check=True,stdout=subprocess.PIPE).stdout).decode())
            if route=="/pulls/8" and not body:
                return pr
            assert body["draft"] and current[0]==3
            repo=dict(full_name=info["repo"])
            pr.update(head=dict(repo=repo,sha=dev.git(root,"rev-parse","HEAD"),ref=p["branch"]),
                      base=dict(repo=repo,sha=target[0],ref="target"),draft=True,merged=False,node_id="PR_test",auto_merge=None,
                      body=body["body"],state="open",number=8,html_url="https://github.com/org/game/pull/8")
            return pr
        self.enterContext(mock.patch("pilot_pr.Draft.api",api))
        def fetch(args,*a,**kw):
            if args[0]=="gh":
                if args[1] == "pr":
                    assert list(args) == ["gh","pr","ready",pr["html_url"]] and current[0]==4 and pr["draft"]
                    pr["draft"]=False
                else:
                    assert args[1] == "api"
                return SimpleResponse(json.dumps(pr).encode())
            try:
                return original(args,*a,**kw)
            except subprocess.CalledProcessError as exc:
                raise ReadError(str((args,exc.stderr))) from exc
        self.enterContext(mock.patch("development_accept.subprocess.run",side_effect=fetch))
        if python:
            with self.assertRaisesRegex(ReadError,"List the acceptance checks"):
                scope(dict(info,job={k:v for k,v in p.items() if k != "acceptance"}))
        shared = dict(info,job=dict(p,codex=p["claude"]))
        with self.assertRaisesRegex(ReadError,"two different models"):
            scope(shared)
        ui=Panel(scope(info))
        if auto:
            ask = ui.ask
            def interrupt_review(title,*args,**kwargs):
                if title==("Authorize a fresh independent review?" if upstream else "Authorize independent review?"):
                    raise ReadError("operator paused before review")
                return ask(title,*args,**kwargs)
            ui.ask=interrupt_review
        srv=start_server(self,ui)
        t=threading.Thread(target=operate,args=("fixture",info,ui),daemon=True)
        t.start()
        approvals=[]
        limit=time.time()+180
        drafts=[]
        restarted=False
        while (t.is_alive() or (auto and not restarted)) and time.time()<limit:
            if not t.is_alive():
                import automatic_draft
                self.assertEqual(ui.data["message"],"operator paused before review")
                key,_,_=automatic_draft.preview("fixture",info)
                ui=Panel(scope(info))
                srv=start_server(self,ui)
                t=threading.Thread(target=operate,args=("fixture",info,ui),kwargs={"auto_key":key},daemon=True)
                restarted=True
                t.start()
            s=json.loads(http(srv,"/state")[1])
            gate=s["gate"]
            if gate:
                if restarted:
                    self.assertEqual(gate["kind"],"play")
                approvals.append(gate["kind"])
                d=dict(nonce=gate["nonce"],binding=gate["binding"])
                if gate["kind"]=="draft":
                    self.assertEqual(current[0],3)
                    self.assertFalse(notes)
                    self.assertFalse(s["can_playtest"])
                    self.assertIn(board.label+" comment preview",s["draft_body"])
                if gate["kind"]=="draft" and upstream:
                    drafts.append(gate["binding"])
                    if len(drafts)==1:
                        target[0]=dev.git(repo,"rev-parse","HEAD")
                        dev.git(repo,"push","-q",str(bare),"HEAD:refs/heads/target")
                if gate["kind"]=="play":
                    d.update(checks=results)
                self.assertEqual(http(srv,"/decision",d)[0],204)
            time.sleep(.04)
        t.join(1)
        if auto:
            import automatic_draft
            latest=json.loads((folder/"state.json").read_bytes())
            with self.assertRaises(ReadError):
                automatic_draft.preview("fixture",info)
            self.assertIn("review",latest["automatic_draft"])
            if changes:
                self.assertIn("Review did not pass",ui.data["message"])
                self.assertFalse(pr or notes)
                self.assertNotIn("publish",latest["automatic_draft"])
                return
            self.assertEqual(latest["automatic_draft"]["publish"]["digest"],latest["draft"]["approval"])
        if interrupt:
            self.assertEqual(ui.data["message"],"simulated discovery timeout")
            self.assertEqual(calls,["codex","save"])
            old=renewal.private_file("development","fixture")
            with self.assertRaises(ReadError):
                renewal.preview("fixture",info,old)
            # Simulate expiry for the preview, leaving the real approval receipts intact.
            with mock.patch.object(renewal,"datetime",wraps=datetime) as clock:
                future=datetime.now(timezone.utc)+timedelta(hours=2)
                clock.now.return_value=future
                key, saved=renewal.preview("fixture",info,old)
                for changes in (dict(running="apply"),dict(verified=True),dict(pending={"target":"review"})):
                    with self.assertRaises(ReadError):
                        renewal.eligible(dict(saved,**changes),old)
                with self.assertRaises(ReadError):
                    renewal.renew("fixture",info,old,"other")
                clock.now.side_effect=[future,datetime.now(timezone.utc),future]
                next_ui=Panel(scope(info))
                t=threading.Thread(target=operate,args=("fixture",info,next_ui,key),daemon=True)
                t.start()
                limit=time.time()+40
                while t.is_alive() and time.time()<limit and not next_ui.data["gate"]:
                    time.sleep(.04)
                try:
                    self.assertEqual(next_ui.data["gate"]["action"] if next_ui.data["gate"] else None,
                                     "Approve review",next_ui.data.get("message"))
                    state=json.loads((folder/"state.json").read_bytes())
                    self.assertTrue(state["verified"])
                    self.assertEqual(state["consumed"],saved["consumed"])
                    self.assertEqual(state["applied"],saved["applied"])
                    self.assertEqual(calls,["codex","save"])
                    self.assertEqual(current[0],2)
                    with self.assertRaises(ReadError):
                        renewal.renew("fixture",info,old,key)
                finally:
                    next_ui.decide({"stop":True})
                    t.join(3)
            return
        self.assertEqual(ui.data["mode"],"complete",ui.data.get("message"))
        self.assertEqual(ui.data["independence"], "Cross-provider review")
        self.assertEqual(ui.data["results"][-1]["independence"], "cross-provider")
        self.assertIn("review passed (cross-provider).", pr["body"])
        if reverse:
            self.assertEqual(calls, ["claude", "codex"])
            self.assertEqual([w["provider"] for w in ui.data["workers"]], calls)
        extra=[]
        if upstream:
            extra=["normal","draft"] if upstream=="guide.md" else ["draft"]
            self.assertEqual(len(set(drafts)),1 if auto else 2)
            self.assertEqual(dev.git(root,"rev-parse","HEAD~3"),target[0])
            state=json.loads((folder/"state.json").read_bytes())
            self.assertEqual(state["release_sync"]["phase"],"complete")
            self.assertEqual(calls.count("codex"),1)
            self.assertEqual(calls.count("save"),int(design))
            self.assertEqual(calls.count("claude"),1+int(upstream=="guide.md"))
            self.assertEqual(len(state["events"]),3)
            if python:
                self.assertTrue((folder/("pre-sync-"+p["base"])/"cases.json").is_file())
                self.assertEqual(len(runs),5)
                self.assertEqual(state["release_sync"]["review"],"fresh" if upstream=="guide.md" else "unchanged")
            else:
                self.assertEqual((folder/("pre-sync-"+p["base"])/"after.png").read_bytes(),(folder/"after.png").read_bytes())
        manual = [] if auto and not upstream else ["normal", "draft"]
        self.assertEqual(approvals, ["start", "patch"] + manual + ([] if auto else extra) + ["play"])
        self.assertEqual(len(notes),2)
        self.assertEqual(current[0],5)
        self.assertEqual(dev.git(bare,"rev-parse","refs/heads/task"),pr["head"]["sha"])
        self.assertEqual(dev.git(root,"diff","--name-only",target[0],"HEAD"),asset if design else target_file)
        if design:
            self.assertEqual((root/other).read_bytes(),b"preserved")
            self.assertIn("m_Color: new",ui.data["serialized"])
        state=json.loads((folder/"state.json").read_bytes())
        self.assertEqual(state["verdict"]["checks"] if python else {k:state["verdict"][k] for k in results},results)
        if python:
            self.assertIn("[9, 8]  before 1  after 2",ui.data["comparison"])
            self.assertIn("2 isolated Python cases passed.",pr["body"])
            self.assertIn("/docs/evidence/fixture/comparison.md",pr["body"])
            self.assertFalse(list(folder.glob("*.png"))+list(folder.glob("unity*")))
            shown=json.dumps({k:v for k,v in ui.data.items() if k not in ("worktree",)})
            for word in ("Unity","Editor","Android",".png"):
                self.assertNotIn(word,pr["body"]+shown)
            if synthetic:
                self.assertNotIn("trello",(json.dumps([state,pr,service.comments])+shown).casefold())
                self.assertEqual([v for k,v in service.sent if k=="transition"],
                                 ["go-develop","go-review","go-test","go-ready-to-merge"])
                self.assertEqual([k for k,_ in service.sent].count("comment"),1)
                self.assertEqual(state["verdict"]["entry"]["id"],"change-2")
                self.assertEqual(state["verdict"]["stage_id"],board_fixture.status(names[5]))
                self.merge_on(board,service,info,pr)
            return
        self.assertEqual(http(srv,"/after")[0],200)
        self.assertTrue((folder/"activity.json").is_file())

    def merge_on(self, board, service, info, pr):
        """Finish on the same provider: a person merges, then the ticket takes its last transition once."""
        import merge_monitor
        merge = "a"*40
        pr.update(merged=True,state="closed",merged_at="2026-01-01T12:00:00Z",merge_commit_sha=merge)
        def api(draft,route="",body=None):
            return dict(name="target",commit=dict(sha=merge)) if route=="/branches/target" else pr
        service.after = lambda stage: self.assertEqual(stage,"Done")
        service.lose.add("transition")
        with mock.patch("pilot_pr.Draft.api",api):
            job = merge_monitor.MergeMonitor("fixture",project.HOME/"trello-reader"/"merge-stop",board_fixture.status("Done"))
            job.tick()
            job.tick()
        self.assertTrue(job.record["completed"])
        self.assertEqual([v for _,v in service.sent].count("go-done"),1)


class SimpleResponse:
    def __init__(self, stdout):
        self.stdout=stdout

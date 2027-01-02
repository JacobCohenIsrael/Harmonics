"""Native pilot station with a local approval dashboard. No inbound jobs or shell interface."""
from datetime import datetime, timedelta, timezone
import argparse
import json
from pathlib import Path
import re
import subprocess
import threading
import time
import traceback
from types import SimpleNamespace
import webbrowser

import board_monitor
from board_connections import ReadError, TemporaryReadError, require
import development as dev
from development_accept import Acceptance
from development_shift import grant_key
from pilot_pr import BaseAdvanced, Draft
import release_sync
import automatic_draft
import worker_roles
import playtest_handoff as delivery
from trello_drill import TrelloDrill
import project
import verification_renewal as renewal
from stage_flow import utc
from station_web import Dashboard, Panel
from trello_drill import private_file
from unity_station import editor

from unity_host import BUSY as IDLE, UnityHost


def same_test_output(previous, current):
    # Only the exact prior entries from the same Editor session may be attributed to the passed tests.
    return bool(previous and previous.get("session") and previous.get("session") == current.get("session")
                and previous.get("entries") and previous["entries"] == current.get("entries")
                and all(r.get("dropped") is False and r.get("reset") is False and
                        len(r["entries"]) == r["groundTruth"]["consoleErrors"] for r in (previous,current)))


def compilation_status(result, ground=None):
    """A warm Editor can finish without compiling anything."""
    require(isinstance(result, dict), "Invalid Unity compile response")
    status = result.get("status")
    if result == {"status": "up_to_date"}:
        require(isinstance(ground, dict) and ground.get("compilationFailed") is False
                and ground.get("compiling") is False and ground.get("seeded") is True
                and type(ground.get("consoleErrors")) is int and ground["consoleErrors"] == 0
                and type(ground.get("ageMs")) in (int, float) and 0 <= ground["ageMs"] <= 5000,
                "Unity returned a short receipt without fresh confirmation of a clean, idle Editor")
        return status
    require(result.get("failed") is False and result.get("compilationFailed") is False
            and result.get("errors") == [], "Unity could not confirm a clean compile. Check the local receipt.")
    require(status in ("completed", "up_to_date"), "Unity did not return a final compile status")
    return status


def scope(info):
    p = info["job"]
    workers = worker_roles.resolve(p)
    require(dev.project_kind(p) == "unity" and "issued" not in p and "expires" not in p and p.get("pipeline") is True and
            re.fullmatch(r"[\w.]+", info["filter"]) and
            all(t.startswith(info["filter"]+".") for t in p["tests"]) and
            info["destination"] == "Ready to Merge" and info["list_id"] not in p["lists"].values() and
            re.fullmatch("[0-9a-f]{24}", info["list_id"]) and
            re.fullmatch(r"https://trello\.com/c/[A-Za-z0-9]+", info["card_url"]),
            "Invalid station policy")
    return dict(title=p["title"], description=p["description"], card=info["card_url"],
                branch=p["branch"], board=info["board_name"], base=p["base"], repo=info["repo"],
                target=info["base_branch"], worktree=p["worktree"], unity_mode="managed-batch",
                stages=[p["route"]["queue"], p["route"]["trigger"],
                        *(s["stage"] for s in p["route"]["steps"]), p["route"]["gate"], info["destination"]],
                operator=info["human"], workers=workers, independence=worker_roles.LABELS[worker_roles.independence(*workers)], files=p["files"],
                context=p["context"], brief=p["brief"], capture=p["capture"], station=info["station"])


class Live(Acceptance):
    def __init__(self, name, stop, ui, info):
        self.ui, self.info = ui, info
        super().__init__(name, stop)
        require({k:v for k,v in self.p.items() if k not in ("issued","expires")} == info["job"],
                "Job inputs changed")
        self.pr = Draft(self, info)
        self.ui.update(base=self.pr.base)
        self.baseline_output = None

    def allowed(self):
        self.ui.check()
        require(private_file("stations", self.name) == self.info, "Station settings changed")
        super().allowed()

    def dispatch(self, role, task):
        index = 0 if role == "implementation" else 1
        label = self.workers[index]["actor"]
        self.ui.event(label + " started " + role, 2 + index)
        meta, result = super().dispatch(role, task)
        self.ui.event(label + (" returned a verdict" if index else " returned a proposal"))
        self.ui.update(results=self.ui.data["results"] + [meta])
        return meta, result

    def validate(self, source):
        card = super().validate(source)
        require(card["shortUrl"] == self.info["card_url"], "Card address changed")
        return card

    def propose(self):
        if "design" in self.p:
            import design_handoff
            return design_handoff.propose(self)
        return super().propose()

    def install(self):
        if "design" in self.p:
            import design_handoff
            return design_handoff.install(self, IDLE)
        return super().install()

    def verify_unity(self, before):
        label = "before" if before else "after"
        data = self.checkout.baseline() if before else self.checkout.snapshot()
        source = dev.hashes(data)
        require(source == (self.scope_files if before else self.s["updated"]), "Unexpected source files")
        options = dict(source=source)
        script = dev.safe_path(self.folder.resolve(), label+".cs")
        require(dev.digest(script.read_bytes()) == self.info[label], "Untrusted preview script")
        self.ui.event("Checking Unity · " + label)
        require(editor(self, options, "script", "eval", "--code", IDLE, "--result-only").strip() == b"false",
                "Editor is busy, playing or has unsaved scenes")
        raw = editor(self, options, "script", "recompile", "--wait", "--format", "json")
        dev.atomic(self.folder/(label+"-compile.json"), raw)
        receipt = json.loads(raw)
        ground = None
        if receipt == {"status": "up_to_date"}:
            self.ui.event("Verifying current Editor compiler state · " + label)
            report = json.loads(editor(self, options, "console", "get", "--level", "error", "--format", "json"))
            ground = report.get("groundTruth") if isinstance(report, dict) else None
            dev.atomic(self.folder/(label+"-compiler-state.json"), json.dumps(ground).encode())
            if (not before and self.baseline_output and isinstance(ground,dict)
                    and same_test_output(self.baseline_output, report)):
                self.ui.event("No new errors since the passing baseline tests")
                ground = dict(ground, consoleErrors=0)
        status = compilation_status(receipt, ground)
        self.ui.event("Unity scripts " + status.replace("_", " ") + " · " + label)
        self.ui.event("Running focused Editor tests · " + label)
        test = dev.test_file(self.folder, self.p, "baseline" if before else "tests")
        raw = editor(self, options, "test", "run", "--mode", "editor", "--filter", self.info["filter"],
                     "--format", "json")
        dev.atomic(test, raw)
        passed = dev.passed(test, self.p["tests"])
        self.ui.event(str(passed["count"]) + " passed · " + label)
        if before and self.host.child is not None:
            report = json.loads(editor(self, options, "console", "get", "--level", "error", "--format", "json"))
            dev.atomic(self.folder/"baseline-console.json", json.dumps(report).encode())
            # Baseline tests may deliberately emit expected exceptions. Require a test stack frame
            # in a passing test for every entry. Never mutate the console or the stored receipt.
            entries = report.get("entries", [])
            names = [json.loads(line)["fullName"] for line in raw.splitlines() if line.strip()]
            if entries and all(e.get("logType") == "Exception" and
                               any(n.split("(")[0].rsplit(".",1)[0] in e.get("stackTrace","")
                                   and n.split("(")[0].rsplit(".",1)[-1] in e.get("stackTrace","")
                                   for n in names) for e in entries):
                self.baseline_output = report
        require(dev.digest(script.read_bytes()) == self.info[label], "Preview script changed")
        image = self.folder/(label+".png")
        require(not image.exists(), "Existing capture. Inspect the journal before retrying")
        measurement = editor(self, options, "script", "eval", "--file", str(script), "--result-only")
        dev.atomic(self.folder/(label+".txt"), measurement)
        require(dev.digest(script.read_bytes()) == self.info[label], "Preview script changed")
        if "design" in self.p:
            import design_handoff
            design_handoff.validate_pair(self.folder, self.p, label, measurement)
        else:
            require((self.info[label+"_text"] in measurement.decode("utf-8")) and
                    "lines=1 truncated=False" in measurement.decode("utf-8"), "Unexpected preview result")
        png = dev.png(image)
        self.ui.images["/"+label] = image.read_bytes()
        self.ui.update(**{label:dict(size=png["size"], count=passed["count"])})
        self.ui.event(label.title() + " capture verified")

    def watch(self):
        delay = 30
        while True:
            self.allowed()
            try:
                sample, plan = self.observe_board()
                require(sample["ticket"] == self.info["card_url"].rsplit("/", 1)[-1], "Wrong workflow ticket")
                if plan["status"] == "move":
                    self.validate(self.names[1])
                    self.ui.event("Ready detected", 1)
                    return
                require(plan["status"] == "waiting" and plan["current"] == self.names[0], "Unexpected stage")
                # The operator can move the card between reads. Wait on the board snapshot
                # and validate the complete ticket at Ready before any work.
                delay = 30
                self.ui.update(checked=utc(), message="Watching Backlog · move this card to Ready in Trello")
            except (TemporaryReadError, subprocess.TimeoutExpired):
                delay = min(300, 2*delay)
                self.ui.event(f"Reader delayed · retrying in {delay}s")
            self.ui.stop.wait(min(delay, max(0, self.ui.deadline-time.time())))

    def pipeline(self):
        s, ui = self.s, self.ui
        require(not any(s.get(k) for k in ("running","pending","inflight","halted","accepted")),
                "Uncertain or completed step. Inspect the private journal")
        if s.get("draft"):
            require(s["draft"].get("confirmed"), "Interrupted publication. Inspect GitHub before continuing")
            return self.finish(s["draft"])
        if s.get("release_sync"):
            return self.prepare_draft()
        if not s.get("proposal"):
            require(not s["events"] and not s.get("consumed"), "Interrupted worker")
            self.scope_files = dev.hashes(self.checkout.baseline())
            require(self.scope_files == self.info["hashes"], "Baseline changed")
            self.watch()
            if not s.get("baseline"):
                self.verify_unity(True)
                s["baseline"] = self.inputs("implement")
                self.j.save()
            inputs = self.inputs("implement")
            require(inputs == s["baseline"] and inputs["source"] == self.info["hashes"], "Baseline changed")
            self.ui.event("Submitting the approved brief to " + self.workers[0]["actor"])
            self.execute("implement", grant_key(self.name, self.p, s, "implement", inputs))
        patch = (self.folder/"change.diff").read_text(encoding="utf-8")
        require(dev.digest(patch) == s["patch"], "Patch file changed")
        ui.update(patch=patch, patch_id=s["patch"], step=2, results=[s["implementation"]])
        if not s.get("applied"):
            key = grant_key(self.name, self.p, s, "apply", self.inputs("apply"))
            if "design" in self.p:
                ui.ask("Save the selected treatment in Unity?", "Save prefab and verify",
                       "Approve one save to " + self.p["files"][0] + " with the settings below. Unity will "
                       "serialize the prefab, repeat the tests and compare both renders to your selection. "
                       "A mismatch blocks review. No commit or push.", key, "patch")
            else:
                ui.ask("Apply this patch in Unity?", "Apply and test", "Review the entire diff below. This allows "
                       "the station to write those exact changes and run Unity compilation, tests and a new capture. "
                       "Editor code runs on this machine. No commit or push.", key, "patch")
            self.execute("apply", key)
            ui.event("Exact patch applied")
        if not s.get("verified"):
            self.verify_unity(False)
            s["verified"] = dev.evidence(self.folder, self.p)
            self.j.save()
        self.host.close()
        if not s.get("reviewed"):
            inputs = self.inputs("review")
            require(inputs["evidence"] == s["verified"], "Evidence changed")
            key = grant_key(self.name, self.p, s, "review", inputs)
            if not automatic_draft.authorize(self,"review",key):
                ui.ask("Authorize independent review?", "Approve review", self.workers[1]["actor"] + " receives the scoped files, task, "
                       "diff and test count without tools. A clean verdict unlocks draft preparation.", key)
            self.execute("review", key)
        self.prepare_draft()

    def publication_step(self):
        return 4 if self.flow.complete else 3

    def publication_stage(self):
        return self.names[self.publication_step()]

    def handoff_preview(self):
        return delivery.message(self)

    def move(self, target):
        if target != self.route["gate"]:
            return super().move(target)
        require(self.s.get("running") == "handoff" and self.s.get("delivery"),
                "Playtest materials are missing")
        delivery.verify_draft(self,self.s["draft"])
        delivery.confirm(self,self.validate(self.names[3]))
        TrelloDrill.move(self,target)

    def prepare_draft(self):
        ui,s = self.ui,self.s
        release_sync.checkpoint(self)
        patch = (self.folder/"change.diff").read_text(encoding="utf-8")
        require(dev.digest(patch) == s["patch"], "Patch changed")
        ui.update(patch=patch,patch_id=s["patch"],step=self.publication_step(),results=s["reports"],mode="working")
        # A release may move while a publication decision is on screen. Drop the old
        # decision, then ask again against the new base. Never replay an attempted push.
        for attempt in range(4):
            if s.get("release_sync"):
                release_sync.finish(self)
            ui.event("Preparing draft and Trello evidence",self.publication_step(),results=s["reports"])
            try:
                preview = self.pr.preview()
                ui.update(draft_body=preview["body"]+"\n\nTrello comment preview\n\n"+preview["handoff"],can_playtest=False)
                if not automatic_draft.authorize(self,"publish",dev.digest(preview),preview):
                    ui.ask("Publish draft and share on Trello?", "Publish draft",
                           "Run repository checks, commit the reviewed patch, preserve the PNGs in commit history, "
                           "push only the task branch and open one draft PR against " + self.pr.base[:12] +
                           ". Post the PR and two private image links on this card before Playtesting. No merge, release or build.", dev.digest(preview), "draft")
                ui.event("Verifying the release base and repository checks")
                report = self.pr.publish(preview)
            except BaseAdvanced as change:
                require(not getattr(self,"auto_scope",None), "Release advanced. Automatic publication cancelled")
                require(not s.get("draft") and attempt < 3,
                        "Release moved repeatedly or during publication. Inspect the branch before continuing")
                release_sync.advance(self,change.head)
                continue
            return self.finish(report)

    def human_gate(self, unchanged, *args):
        while True:
            self.ui.update(can_playtest=not self.s.get("playtest_pid"))
            answer = self.ui.ask(*args)
            if not answer.get("open_editor"):
                self.ui.update(can_playtest=False)
                return answer
            self.allowed()
            require(self.flow.complete and self.s.get("reviewed") and not self.s.get("playtest_pid")
                    and unchanged(), "Reviewed work changed before playtest launch")
            self.s["playtest_pid"] = self.host.playtest()
            self.j.save()

    def finish(self, report):
        ui = self.ui
        ui.event("Verifying draft and evidence", self.publication_step(), results=self.s["reports"])
        delivery.deliver(self,report)
        ui.event("Playtest materials confirmed on Trello",4,pr=report["url"],head=report["head"])
        args = SimpleNamespace(repo=self.info["repo"], number=report["number"], base=self.info["base_branch"],
                               destination=self.info["destination"], list_id=self.info["list_id"],
                               human=self.info["human"], editor="pending", device="pending")
        preview = self.inspect(args)
        require(preview["head"] == report["head"], "Draft changed")
        answer = delivery.collect(self,preview,lambda: self.inspect(args) == preview)
        args.editor, args.device = answer["editor"], answer["device"]
        preview.update(editor=args.editor, device=args.device)
        args.approve = grant_key(self.name, self.p, self.s, "accept", preview)
        self.accept(args)
        ui.event("Ready to Merge · PR ready for review, unmerged", 5, mode="complete")

def operate(name, info, ui, resume_key=None, playtesting_key=None, renew_handoff=False, auto_key=None):
    folder = project.HOME/"evidence"/name
    profile = project.HOME/"development"/(name+".json")
    folder.mkdir(mode=0o700, exist_ok=True, parents=True)
    profile.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    try:
        require(not (folder/"revoked").exists(), "This run has been stopped")
        if "design" in info["job"]:
            import design_handoff as design
            policy = info["job"]
            design.verify(policy)
            spec = policy["design"]
            ref = project.HOME/"evidence"/spec["study"]
            chosen = spec["approved"]
            for n in (0,1):
                key = chosen["slot"]+str(n)
                blob = (ref/(key+".png")).read_bytes()
                require(dev.digest(blob) == chosen["images"][key], "Selected reference changed")
                ui.images["/reference"+str(n)] = blob
            ui.update(treatment=chosen["name"], preserved=list(spec["preserve"]))
            if (folder/"serialized.diff").exists():
                ui.update(serialized=(folder/"serialized.diff").read_text(encoding="utf8"))
        require((resume_key is None and playtesting_key is None and auto_key is None) or profile.exists(), "No existing shift to resume")
        if profile.exists():
            p = private_file("development", name)
            ui.deadline = datetime.fromisoformat(p["expires"]).timestamp()
            ui.update(expires=p["expires"])
            for label in ("before","after"):
                path = folder/(label+".png")
                if path.exists():
                    ui.images["/"+label] = path.read_bytes()
                    ui.update(**{label:dict(size=dev.png(path)["size"])})
            activity = folder/"activity.json"
            if activity.exists():
                previous = json.loads(activity.read_bytes())
                if (previous.get("card") == info["card_url"] and previous.get("expires") == p["expires"]
                        and previous.get("branch") == info["job"]["branch"]):
                    ui.update(step=previous["step"], events=previous["events"])
            if resume_key is None and playtesting_key is None and auto_key is None:
                ui.ask("Resume this existing shift?", "Resume shift", "Keep the original expiry. Harmonics manages a GPU batch Editor for verification. Interrupted "
                       "writes and worker calls require inspection and will not be repeated.", dev.digest([info,p]))
        else:
            if "design" in info["job"]:
                policy = info["job"]
                require(dev.hashes(dev.Checkout(policy).baseline()) == info["hashes"], "Baseline changed")
            ui.ask("Start a 60-minute shift?", "Start shift", "Watch this card only. When it reaches Ready, "
                   "start a GPU batch Editor, verify the baseline, move to development and let the assigned worker propose a patch without tools. "
                   "File edits, review, publishing and acceptance require separate decisions.", dev.digest(info), "start")
        with board_monitor.exclusive(project.HOME/"trello-reader") as stop:
            require(private_file("stations", name) == info, "Profile changed")
            if renew_handoff:
                require(playtesting_key and not ui.stop.is_set() and not stop.exists(), "Missing handoff renewal")
                p, checkpoint = renewal.renew(name,info,p,playtesting_key,handoff=True)
                ui.deadline = datetime.fromisoformat(p["expires"]).timestamp()
                ui.event("Shift renewed · preserving the verified patch",expires=p["expires"],mode="working")
            elif resume_key is not None:
                require(not ui.stop.is_set() and not stop.exists(), "Stopped before renewal")
                p, checkpoint = renewal.renew(name, info, p, resume_key)
                ui.deadline = datetime.fromisoformat(p["expires"]).timestamp()
                ui.event("Shift renewed · verifying saved patch " + checkpoint["patch"][:12], 2, expires=p["expires"])
            elif ui.deadline is None:
                start = datetime.now(timezone.utc).replace(microsecond=0)
                end = start + timedelta(hours=1)
                p = dict(info["job"], issued=start.isoformat(), expires=end.isoformat())
                with profile.open("x", encoding="utf-8") as out:
                    json.dump(p, out)
                ui.deadline = end.timestamp()
                ui.update(expires=p["expires"])
            ui.event("Station online · checking the coordinator")
            live = Live(name, stop, ui, info)
            if auto_key is not None:
                automatic_draft.arm(live,auto_key)
            if resume_key is not None:
                require(live.p == p and live.s == checkpoint, "Renewed checkpoint changed")
                renewal.eligible(live.s, live.p)
                live.validate(live.names[2])
            if playtesting_key is not None:
                if renew_handoff:
                    require(live.p == p and live.s == checkpoint, "Renewed handoff changed")
                    release_sync.checkpoint(live)
                else:
                    require(release_sync.checkpoint(live) == playtesting_key, "Playtesting checkpoint changed")
                live.validate(live.publication_stage())
                ui.event("Resumed handoff · checking release",live.publication_step(),mode="working")
            with UnityHost(live.checkout.root, folder, ui.event, live.allowed) as live.host:
                live.pipeline()
    except Exception as error:
        state = "stopped" if ui.revoked.is_set() else "interrupted" if ui.stop.is_set() else "blocked"
        msg = str(error) if isinstance(error, ReadError) else type(error).__name__
        if isinstance(error, subprocess.CalledProcessError):
            msg = Path(str(error.cmd[0])).name + " returned " + str(error.returncode)
        ui.event(msg, mode=state, gate=None)
        print(utc(), state, msg, flush=True)
        traceback.print_tb(error.__traceback__)
    finally:
        # Only the explicit dashboard decision revokes a resumable profile.
        if ui.revoked.is_set() and profile.exists():
            (folder/"revoked").touch()
        dev.atomic(folder/"activity.json", ui.snapshot())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--port", type=int, default=4318)
    parser.add_argument("--open", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--preview-renewal", action="store_true", help="Validate and identify an expired verification checkpoint")
    group.add_argument("--renew-verification", metavar="DIGEST", help="Renew that exact checkpoint for one hour and resume at verification")
    group.add_argument("--resume-playtesting", metavar="DIGEST", help="Resume the exact local handoff without publishing")
    group.add_argument("--preview-handoff",action="store_true",help="Check an expired verified handoff")
    group.add_argument("--renew-handoff",metavar="DIGEST",help="Renew only the pinned verified handoff for one hour")
    group.add_argument("--preview-delivery",action="store_true",help="Inspect a verified review and private draft scope")
    group.add_argument("--auto-deliver",metavar="DIGEST",help="Authorize one review and publish only on a clean pass")
    args = parser.parse_args()
    require(re.fullmatch("[a-zA-Z0-9_-]+", args.name), "Invalid profile")
    info = private_file("stations", args.name)
    ui = Panel(scope(info))
    if args.preview_delivery:
        key,bound,_ = automatic_draft.preview(args.name,info)
        print(json.dumps({k:bound[k] for k in ("repository","branch","target","base","patch","reviewer","expires")}))
        print(key)
        return
    if args.preview_handoff:
        digest,state = renewal.handoff_preview(args.name,info,private_file("development",args.name))
        print("Resume verified handoff",state["patch"],info["card_url"],"for 60 minutes")
        print(digest)
        return
    if args.preview_renewal:
        digest, state = renewal.preview(args.name, info, private_file("development", args.name))
        print("Verify saved patch", state["patch"], "for", info["card_url"], "for 60 minutes")
        print(digest)
        return
    folder = project.HOME/"evidence"/args.name
    with Dashboard(args.port, ui) as server:
        # Local OS account is the trust boundary. The capability never reaches Docker or Trello.
        folder.mkdir(mode=0o700, exist_ok=True, parents=True)
        launch = folder/"launch.url.txt"
        url = server.origin + "/#" + server.token
        dev.atomic(launch, url.encode())
        print("Local dashboard", server.origin, "· private launch file", launch, flush=True)
        if args.open:
            webbrowser.open(url)
        worker = threading.Thread(target=operate, args=(args.name, info, ui, args.renew_verification, args.resume_playtesting or args.renew_handoff, bool(args.renew_handoff), args.auto_deliver), daemon=False)
        worker.start()
        try:
            server.timeout = 0.5
            end = time.monotonic()+86400
            while time.monotonic() < end or worker.is_alive() and ui.deadline:
                server.handle_request()
        finally:
            ui.stop.set()
            worker.join()
            if launch.exists() and launch.read_text() == url:
                launch.unlink()


if __name__ == "__main__":
    main()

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
import project
import verification_renewal as renewal
from stage_flow import utc
from station_web import Dashboard, Panel
from board_job import BoardJob, private_file
from ticket_board import EARLIER, OPERATIONS, field
import acceptance_checks
import project_checks


def scope(info):
    p = info["job"]
    workers = worker_roles.resolve(p)
    checks = project_checks.adapter(project.HOME/"evidence", p)
    checks.station(info)
    accept = acceptance_checks.of(p)
    ticket_board = project.load_project(p["project"])
    ticket_board.needs(*OPERATIONS)
    _, stages = ticket_board.bind(p)
    ticket_board.check_id(field(info, "stage_id"))
    ticket_board.identifier(field(info, "ticket_url"))
    if "tester" in info or EARLIER["tester"] in info:
        tester = field(info, "tester")
        require(isinstance(tester, str), "Invalid tester")
        ticket_board.check_member(tester)
    require("issued" not in p and "expires" not in p and
            info["destination"] == "Ready to Merge" and field(info, "stage_id") not in stages.values(),
            "Invalid station policy")
    return dict(title=p["title"], description=p["description"], card=field(info, "ticket_url"),
                branch=p["branch"], board=info["board_name"], base=p["base"], repo=info["repo"],
                target=info["base_branch"], worktree=p["worktree"], runtime=checks.runtime,
                acceptance=[dict(id=r["id"], label=r["label"]) for r in accept.rows], playtest=checks.launch or "",
                stages=[p["route"]["queue"], p["route"]["trigger"],
                        *(s["stage"] for s in p["route"]["steps"]), p["route"]["gate"], info["destination"]],
                operator=info["human"], workers=workers, independence=worker_roles.LABELS[worker_roles.independence(*workers)], files=p["files"],
                context=p["context"], brief=p["brief"], capture=checks.caption, station=info["station"])


class Live(Acceptance):
    def __init__(self, name, stop, ui, info):
        self.ui, self.info = ui, info
        super().__init__(name, stop)
        require({k:v for k,v in self.p.items() if k not in ("issued","expires")} == info["job"],
                "Job inputs changed")
        self.pr = Draft(self, info)
        self.ui.update(base=self.pr.base)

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
        ticket = super().validate(source)
        require(ticket["url"] == field(self.info, "ticket_url"), "Ticket address changed")
        return ticket

    def propose(self):
        return self.checks.propose(self, super().propose)

    def install(self):
        return self.checks.install(self, super().install)

    def watch(self):
        delay = 30
        while True:
            self.allowed()
            try:
                sample, plan = self.observe_board()
                require(sample["ticket"] == self.board.identifier(field(self.info, "ticket_url")), "Wrong workflow ticket")
                if plan["status"] == "move":
                    self.validate(self.names[1])
                    self.ui.event("Ready detected", 1)
                    return
                require(plan["status"] == "waiting" and plan["current"] == self.names[0], "Unexpected stage")
                # The operator can move the ticket between reads. Wait on the board snapshot
                # and validate the complete ticket at Ready before any work.
                delay = 30
                self.ui.update(checked=utc(), message=f"Watching {self.names[0]} · move this ticket to {self.names[1]}")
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
                self.checks.verify(self, True)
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
            ui.ask(*self.checks.apply_request, key, "patch")
            self.execute("apply", key)
            ui.event("Exact patch applied")
        if not s.get("verified"):
            self.checks.verify(self, False)
            s["verified"] = self.checks.evidence(s)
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
        BoardJob.move(self,target)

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
            ui.event(f"Preparing draft and {self.board.label} evidence",self.publication_step(),results=s["reports"])
            try:
                preview = self.pr.preview()
                ui.update(draft_body=preview["body"]+f"\n\n{self.board.label} comment preview\n\n"+preview["handoff"],can_playtest=False)
                if not automatic_draft.authorize(self,"publish",dev.digest(preview),preview):
                    ui.ask(f"Publish draft and share on {self.board.label}?", "Publish draft",
                           "Run repository checks, commit the reviewed patch, preserve the evidence in commit history, "
                           "push only the task branch and open one draft PR against " + self.pr.base[:12] +
                           ". Post the PR and its private evidence links on this ticket before " + self.route["gate"] + ". No merge, release or build.", dev.digest(preview), "draft")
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
            self.ui.update(can_playtest=bool(self.checks.launch) and not self.s.get("playtest_pid"))
            answer = self.ui.ask(*args)
            if not answer.get("open_playtest"):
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
        ui.event("Playtest materials confirmed on " + self.board.label,4,pr=report["url"],head=report["head"])
        args = SimpleNamespace(repo=self.info["repo"], number=report["number"], base=self.info["base_branch"],
                               destination=self.info["destination"], stage_id=field(self.info, "stage_id"),
                               human=self.info["human"], checks=dict.fromkeys(self.accepts.ids, "pending"))
        preview = self.inspect(args)
        require(preview["head"] == report["head"], "Draft changed")
        answer = delivery.collect(self,preview,lambda: self.inspect(args) == preview)
        args.checks = answer["checks"]
        preview.update(self.accepts.pack(args.checks))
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
        checks = project_checks.adapter(folder, info["job"]) if info["job"] else None
        if checks:
            checks.prepare(info, ui)
        require((resume_key is None and playtesting_key is None and auto_key is None) or profile.exists(), "No existing shift to resume")
        if profile.exists():
            p = private_file("development", name)
            ui.deadline = datetime.fromisoformat(p["expires"]).timestamp()
            ui.update(expires=p["expires"])
            if checks:
                checks.show(ui)
            activity = folder/"activity.json"
            if activity.exists():
                previous = json.loads(activity.read_bytes())
                if (previous.get("card") == field(info, "ticket_url") and previous.get("expires") == p["expires"]
                        and previous.get("branch") == info["job"]["branch"]):
                    ui.update(step=previous["step"], events=previous["events"])
            if resume_key is None and playtesting_key is None and auto_key is None:
                ui.ask("Resume this existing shift?", "Resume shift", "Keep the original expiry. Interrupted "
                       "writes and worker calls require inspection and will not be repeated.", dev.digest([info,p]))
        else:
            require(dev.hashes(dev.Checkout(info["job"]).baseline()) == info["hashes"], "Baseline changed")
            ui.ask("Start a 60-minute shift?", "Start shift", "Watch this ticket only. When it reaches " + info["job"]["route"]["trigger"] + ", " +
                   checks.start + ", move to development and let the assigned worker propose a patch without tools. "
                   "File edits, review, publishing and acceptance require separate decisions.", dev.digest(info), "start")
        with board_monitor.exclusive(project.board_lock()) as stop:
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
            with live.checks.host(live.checkout.root, ui.event, live.allowed) as live.host:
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
        print("Resume verified handoff",state["patch"],field(info,"ticket_url"),"for 60 minutes")
        print(digest)
        return
    if args.preview_renewal:
        digest, state = renewal.preview(args.name, info, private_file("development", args.name))
        print("Verify saved patch", state["patch"], "for", field(info, "ticket_url"), "for 60 minutes")
        print(digest)
        return
    folder = project.HOME/"evidence"/args.name
    with Dashboard(args.port, ui) as server:
        # Local OS account is the trust boundary. The capability never reaches Docker or the board.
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

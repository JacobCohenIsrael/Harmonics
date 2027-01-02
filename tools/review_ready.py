"""Publish a verified PR for review. Reconcile an already accepted ticket without replaying its move."""
import argparse
import json
import re
import subprocess
import sys

import acceptance_checks
import board_monitor
import development as dev
import playtest_handoff as delivery
import project
from board_connections import ReadError, require
from board_job import private_file
from development_accept import verified_head
from development_shift import Development, granted
from pilot_pr import Draft
from stage_flow import utc
from ticket_board import field


def read_pr(job, verdict, release):
    report = job.s["draft"]
    repo = job.info["repo"] if hasattr(job,"info") else report["url"].split("github.com/")[-1].split("/pull/")[0]
    number = report["number"]
    require(re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+",repo) and type(number) is int and number > 0
            and verdict["pr"] == report["url"] == f"https://github.com/{repo}/pull/{number}"
            and verdict["head"] == report["head"] and report.get("confirmed")
            and verdict["patch"] == job.s["reviewed"]["patch"] == job.s["patch"]
            and verdict["evidence"] == job.s["reviewed"]["evidence"]
            and verdict["destination"] == "Ready to Merge"
            and acceptance_checks.of(job.p).complete(verdict),
            "Missing approval for this PR and revision")
    job.allowed()
    if getattr(job, "pr", None):
        require(job.pr.repo == repo and report.get("github_review") == job.pr.review_rule,
                "GitHub publication policy changed")
        pr = job.pr.api("/pulls/" + str(number))
    else:
        require("github_review" not in report, "App publication needs the original station")
        raw = subprocess.run(["gh","api","--hostname","github.com",f"repos/{repo}/pulls/{number}"],
                             stdout=subprocess.PIPE,check=True,timeout=25).stdout
        pr = json.loads(raw)
    require(pr["number"] == number and pr["html_url"] == verdict["pr"]
            and pr["base"]["repo"]["full_name"] == repo and type(pr["draft"]) is bool
            and "auto_merge" in pr and pr["auto_merge"] is None
            and verified_head(job.checkout.p,job.s,pr,verdict["base"],verified_release=release) == verdict["head"],
            "Unexpected PR state, revision or auto-merge setting")
    return pr


def ensure_ready(job, verdict, *, release=None):
    """Record intent before the only write. A lost response can only be reconciled by reading."""
    pr = read_pr(job,verdict,release)
    scope = dev.digest([job.s["binding"],verdict,pr["node_id"]])
    receipt = job.s.get("review_ready")
    if receipt:
        require(receipt["scope"] == scope, "Different PR or verdict after review handoff")
    if pr["draft"]:
        require(not receipt, "Unconfirmed review handoff. Inspect GitHub before retrying")
        receipt = job.s["review_ready"] = dict(scope=scope,head=verdict["head"],url=verdict["pr"],requested=utc())
        job.j.save()
        job.allowed()
        try:
            if getattr(job, "pr", None):
                job.pr.run("gh", "pr", "ready", verdict["pr"], timeout=30)
            else:
                subprocess.run(["gh","pr","ready",verdict["pr"]],check=True,timeout=30,
                               stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
            # Do not retry a possibly completed mutation.
            pass
        current = read_pr(job,verdict,release)
        require(current["node_id"] == pr["node_id"] and current["draft"] is False,
                "GitHub did not confirm ready for review. The ticket has not been moved")
    elif not receipt:
        receipt = job.s["review_ready"] = dict(scope=scope,head=verdict["head"],url=verdict["pr"],
                                             already_ready=True)
    if not receipt.get("confirmed"):
        receipt["confirmed"] = utc()
        job.j.save()
    print(utc(),"Ready for review confirmed",verdict["pr"],verdict["head"][:12],flush=True)


class FeedbackChanged(ReadError):
    """The accepted discussion no longer matches the tester's comments."""


class AcceptedHandoff(Development):
    """Read a completed station receipt. No worker, acceptance, publication or board writes."""

    def __init__(self,name,stop):
        self.info = private_file("stations",name)
        super().__init__(name,stop)
        s, info = self.s, self.info
        require({k:v for k,v in self.p.items() if k not in ("issued","expires")} == info["job"]
                and self.flow.complete and s.get("accepted") and s.get("verdict")
                and not any(s.get(k) for k in ("running","pending","inflight","halted")),
                "Expected a completed playtest handoff")
        v = self.verdict = s["verdict"]
        require(granted(s["consumed"]["accept"]["digest"], self.name, self.p, s, "accept", v)
                and v["destination"] == info["destination"] == "Ready to Merge"
                and field(v,"stage_id") == field(info,"stage_id") and v["base"] == info["base_branch"]
                and v["human"] == info["human"] and v["head"] == s["draft"]["head"]
                and v["pr"] == s["draft"]["url"] and v["evidence"] == s["reviewed"]["evidence"],
                "Playtest acceptance no longer matches the station")
        self.stages = {**self.stages,v["destination"]:field(v,"stage_id")}
        self.pr = Draft(self,info)

    def allowed(self):
        require(not self.stop.exists() and not (self.folder/"revoked").exists()
                and private_file("stations",self.name) == self.info
                and private_file("development",self.name) == self.p
                and json.loads(self.j.path.read_text(encoding="utf-8")) == self.s
                and self.board.watched(), "Station stopped or receipt changed")

    def check_ticket(self):
        v = self.verdict
        ticket = self.validate(v["destination"])
        require(ticket["url"] == field(self.info,"ticket_url"), "Wrong accepted ticket")
        items = delivery.eligible(self,v["entry"],ticket)
        if "feedback" in v:
            log = json.loads((self.folder/"playtest-monitor.json").read_text(encoding="utf-8"))
            note = self.s["delivery"]
            decision = log["decision"]
            require(log["accepted"] == self.s["accepted"] and decision["action"] == "approve"
                    and not log.get("rework") and decision["digest"] == v["feedback"]
                    and decision["head"] == v["head"]
                    and acceptance_checks.of(self.p).unpack(decision) == acceptance_checks.of(self.p).unpack(v),
                    "Accepted feedback receipt changed")
            matches = any(dev.digest([dev.digest(["playtest-monitor-v1", self.info,self.p,v["entry"],
                                                  self.s["draft"],log["anchor"],note,self.s["reviewed"],waiver]),
                                      items]) == v["feedback"] for waiver in (False,True))
        else:
            matches = items and [item["id"] for item in items] == self.s["feedback"]["ids"]
        if not matches:
            raise FeedbackChanged("Accepted feedback changed or new feedback arrived")

    def preview(self):
        from playtest_monitor import ensure_commit
        v, pr = self.verdict,self.pr
        self.check_ticket()
        release = pr.api("/branches/"+pr.target)["commit"]["sha"]
        # This is a review request for an already accepted commit. Never grant acceptance
        # on a new build or modify the original verdict when the target advances.
        ensure_commit(pr,release)
        previous = v.get("release",pr.base)
        require(pr.git("merge-base",previous,release) == previous and
                pr.git("merge-base",release,v["head"]) == pr.base,"Unexpected release history")
        paths = pr.run("git","diff","--no-ext-diff","--no-renames","--name-only","-z",previous,release,"--")
        protected = set(self.p["files"] + self.p["context"])
        protected.update(self.p.get("design",{}).get("approved",{}).get("files",{}))
        require(not {path.casefold() for path in paths.decode().split("\0")}.intersection(
            path.casefold() for path in protected), "Release overlaps reviewed files. Reverify first")
        delivery.verify_draft(self,self.s["draft"],verified_release=release,require_draft=False)
        live = read_pr(self,v,release)
        self.check_ticket()
        require(pr.api("/branches/"+pr.target)["commit"]["sha"] == release,"Release changed during inspection")
        scope = dict(action="ready-for-review",url=v["pr"],head=v["head"],target=v["base"],
                     release=release,card=field(self.info,"ticket_url"),accepted=self.s["accepted"])
        return scope,dev.digest([scope,live["node_id"],v,self.s["binding"]]),live["draft"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview",action="store_true")
    mode.add_argument("--reconcile",metavar="DIGEST")
    args = parser.parse_args()
    require(re.fullmatch("[a-zA-Z0-9_-]+",args.name),"Invalid station")
    directory = project.board_lock()
    require(not (directory/"stop").exists(),"Station stop is set")
    with board_monitor.exclusive(directory) as stop:
        job = AcceptedHandoff(args.name,stop)
        scope,key,draft = job.preview()
        print(json.dumps(dict(scope,digest=key,draft=draft)),flush=True)
        if args.reconcile:
            require(key == args.reconcile,"PR handoff changed after preview")
            ensure_ready(job,job.verdict,release=scope["release"])


if __name__ == "__main__":
    try:
        main()
    except ReadError as error:
        sys.exit(str(error))

"""One accepted ticket, one verified PR, one terminal board move."""
import argparse
from datetime import datetime, timezone
import json
import queue
import re
import subprocess
import sys

import acceptance_checks
import board_monitor
from board_connections import ReadError, TemporaryReadError, require
from board_job import BoardJob
import development as dev
import github_review
import project
from review_ready import AcceptedHandoff, FeedbackChanged
from stage_flow import Journal, utc
from ticket_board import field


def sha(value):
    require(isinstance(value,str) and re.fullmatch(r"[a-f0-9]{40}",value), "Invalid GitHub revision")
    return value


def check_pr(scope, pr):
    require(pr["node_id"] == scope["node"] and pr["number"] == scope["number"]
            and pr["html_url"] == scope["url"] and pr["base"]["repo"]["full_name"] == scope["repo"]
            and pr["base"]["ref"] == scope["target"] and pr["head"]["sha"] == scope["head"]
            and pr["head"]["ref"] == scope["branch"]
            and pr["head"]["repo"]["full_name"] == scope["repo"], "PR source, revision or target changed")
    if pr["merged"] is True:
        require(pr["state"] == "closed" and pr.get("merged_at"), "Unconfirmed merge")
        return sha(pr["merge_commit_sha"])
    require(pr["merged"] is False and pr["state"] == "open" and pr["draft"] is False,
            "PR closed without merging or returned to draft")
    return None


def on_branch(merge, tip, compare):
    if merge != tip:
        result = compare("/compare/"+merge+"..."+tip)
        require(result["status"] == "ahead" and result["merge_base_commit"]["sha"] == merge,
                "Merge commit is not confirmed on the target branch")


def ready_for_merge(scope, pr, branch, view, repo, allow_empty):
    require(check_pr(scope,pr) is None and pr["auto_merge"] is None
            and repo["allow_merge_commit"] and repo["delete_branch_on_merge"] is False
            and repo["permissions"]["push"] is True, "Merge settings changed")
    require(view["headRefOid"] == scope["head"] and view["baseRefName"] == scope["target"]
            and view["state"] == "OPEN" and view["isDraft"] is False
            and view["autoMergeRequest"] is None, "Unexpected GitHub review state")
    require(view["reviewDecision"] in ("","APPROVED") and
            all(r["state"] not in ("CHANGES_REQUESTED","REQUEST_CHANGES") for r in view["latestReviews"]),
            "Outstanding review requirement")
    checks = view["statusCheckRollup"]
    policy = branch.get("protection",{}).get("required_status_checks") or {}
    required = set(policy.get("contexts",[])) | {c["context"] for c in policy.get("checks",[])}
    if not checks:
        require(allow_empty and checks == [] and not required and branch["protected"] is False,
                "No passing checks or approval for an unprotected branch without checks")
    else:
        passed = set()
        for c in checks:
            if c.get("status") == "COMPLETED" and c.get("conclusion") == "SUCCESS":
                passed.add(c["name"])
            elif c.get("state") == "SUCCESS":
                passed.add(c["context"])
            else:
                return False
        if not required <= passed:
            return False
    return (pr["mergeable"] is True and pr["mergeable_state"] == "clean" and
            view["mergeable"] == "MERGEABLE" and view["mergeStateStatus"] == "CLEAN")


class ReleaseChanged(ReadError):
    """The tip bound to the native review is no longer current."""


class MergeMonitor(AcceptedHandoff):
    def __init__(self,name,stop,done_id):
        super().__init__(name,stop)
        self.board.check_id(done_id)
        require("Done" not in self.stages and done_id not in self.stages.values(), "Invalid Done stage")
        self.stages["Done"] = done_id
        report, v, ready = self.s["draft"], self.verdict, self.s["review_ready"]
        require(ready.get("confirmed") and ready["head"] == v["head"] and ready["url"] == v["pr"]
                and self.s["patch"] == v["patch"] == self.s["reviewed"]["patch"]
                and self.s["reports"][-1]["result"] == "pass"
                and acceptance_checks.of(self.p).complete(v),
                "Review or acceptance receipt missing")
        number = report["number"]
        require(type(number) is int and number > 0 and
                ready["url"] == f"https://github.com/{self.pr.repo}/pull/{number}", "Unexpected PR identity")
        self.path = "/pulls/"+str(number)
        live = self.pr.api(self.path)
        require(ready["scope"] == dev.digest([self.s["binding"],v,live["node_id"]]),
                "PR or reviewed verdict changed")
        self.bound = dict(repo=self.pr.repo,number=number,url=v["pr"],node=live["node_id"],head=sha(v["head"]),
                          branch=self.pr.source,target=self.pr.target,card=field(self.info,"ticket_url"),
                          board=self.p["board"] if "board" in self.p else self.p["scope"],
                          card_id=self.ticket,source_list=field(v,"stage_id"),done=done_id,
                          accepted=self.s["accepted"],review_ready=ready["scope"])
        check_pr(self.bound,live)
        self.key = dev.digest(["watch-merge-v1",self.bound])
        self.log = Journal(self.folder/"merge-monitor.json",self.key)
        self.record = self.log.state

        self.rule = github_review.policy(self.info)
        require(report.get("github_review") == self.rule, "Publication policy changed")
        self.use_review = False
        if self.rule:
            github_review.verify_author(self.rule, live)
            self.release = sha(v.get("release", self.pr.base))

    def review_key(self, allow_empty):
        require(self.rule and self.s["draft"].get("github_review") == self.rule,
                "GitHub review requires a bot-authored handoff")
        return dev.digest(["github-approval-v1", self.key, self.rule, self.release, allow_empty])

    def read_approval(self):
        rows = self.pr.api(self.path + "/reviews?per_page=100")
        return github_review.approval(rows, self.rule["reviewer_id"], self.bound["head"],
                                      self.s["review_ready"]["confirmed"])

    def allowed(self):
        super().allowed()
        require(not (self.folder/"merge-lock"/"stop").exists(), "Merge monitor stopped")

    def board_stage(self):
        snap = self.fetch()
        ends = {label:self.stage_id(label) for label in (self.verdict["destination"],"Done")}
        require(self.mapped(snap,ends), "Board stages changed")
        item = self.find(snap)
        require(item, "Missing or ambiguous source ticket")
        stage = next((label for label,key in ends.items() if key == item["stage"]),None)
        require(stage, "Unexpected ticket stage")
        # A board can set the completion flag when a ticket enters Done.
        ticket = BoardJob.validate(self,stage) if stage == "Done" else self.validate(stage)
        require(ticket["url"] == self.bound["card"], "Ticket address changed")
        return stage

    def target(self):
        branch = self.pr.api("/branches/"+self.bound["target"])
        require(branch["name"] == self.bound["target"], "Release branch renamed")
        return branch

    def preview(self, allow_empty, use_review=False):
        self.allowed()
        current = self.board_stage()
        pr = self.pr.api(self.path)
        merge = check_pr(self.bound,pr)
        require(merge or current != "Done", "Ticket in Done without verified merge")
        base = sha(self.target()["commit"]["sha"])
        permit = dev.digest(["normal-merge-v1",self.key,base,allow_empty])
        if self.record.get("hold"):
            return dict(self.bound, watch=self.key, stage=current, merge=merge, base=base,
                        hold=self.record["hold"], approval=None, observe_only=True)
        if use_review:
            key = self.review_key(allow_empty)
            require(not merge and base == self.release, "Expected the accepted release tip")
            self.check_ticket()
            return dict(self.bound, watch=key, stage=current, base=base, github_review=self.rule,
                        allow_empty=allow_empty, review=self.read_approval())
        return dict(self.bound,watch=self.key,stage=current,merge=merge,base=base,
                    allow_empty=allow_empty,approval=permit if not merge and not self.rule else None)

    def attempt(self, permit, allow_empty, review=None):
        if getattr(self, "rule", None):
            require(self.use_review and review, "A native GitHub approval is required")
        require(not self.record.get("merge_attempt"), "Merge already attempted")
        self.check_ticket()
        require(self.board_stage() == self.verdict["destination"],"Card left Ready to Merge")
        repo = self.pr.api()
        view = json.loads(self.pr.run("gh","pr","view",self.bound["url"],"--json",
                         "headRefOid,baseRefName,state,isDraft,reviewDecision,mergeStateStatus,"
                         "mergeable,autoMergeRequest,statusCheckRollup,latestReviews"))
        live = self.pr.api(self.path)
        branch = self.target()
        base = sha(branch["commit"]["sha"])
        if review and base != self.release:
            raise ReleaseChanged("Release tip changed after acceptance")
        require(permit == dev.digest(["normal-merge-v1",self.key,base,allow_empty]),
                "Approved release revision or policy changed")
        if not ready_for_merge(self.bound,live,branch,view,repo,allow_empty):
            return
        if review:
            github_review.verify_author(self.rule, live)
            if self.read_approval() != review:
                return
        # Fetching checks and reviews can take long enough for a new comment or push.
        self.check_ticket()
        if sha(self.target()["commit"]["sha"]) != base:
            raise ReleaseChanged("Release tip changed during merge checks")
        self.allowed()
        self.record["merge_attempt"] = dict(approved=permit,base=base,head=self.bound["head"],
                                            requested=utc(),checks=len(view["statusCheckRollup"]),
                                            github_review=review)
        self.log.save()
        # Never retry an ambiguous mutation. Only the observed PR and target can unlock Done.
        try:
            self.pr.run("gh","api","--hostname","github.com","--method","PUT",
                        self.pr.slug+self.path+"/merge","-f","sha="+self.bound["head"],
                        "-f","merge_method=merge",timeout=30)
        except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
            print(utc(),"Unconfirmed merge request. Continuing read-only monitoring.",flush=True)

    def confirm(self, merge):
        require(check_pr(self.bound,self.pr.api(self.path)) == merge,"PR merge changed")
        tip = sha(self.target()["commit"]["sha"])
        on_branch(merge,tip,self.pr.api)
        self.record["verified"] = dict(head=self.bound["head"],target=self.bound["target"],
                                       commit=merge,tip=tip,at=utc())

    def finish(self, merge):
        stage = self.board_stage()
        self.confirm(merge)
        if stage != "Done":
            require(not self.record["pending"],"Unconfirmed board move. Inspect the board before retrying")
            self.validate(self.verdict["destination"])
            self.record["pending"] = dict(requested=utc(),commit=merge)
            self.log.save()
            try:
                self.move("Done")
            except (TemporaryReadError,subprocess.TimeoutExpired,queue.Empty):
                pass
            require(self.board_stage()=="Done","Unconfirmed board move. Inspect the board")
        self.record.update(completed=utc(),status="done",move=self.record["pending"],pending=None)
        self.log.save()
        print(utc(),"Done confirmed",self.bound["card"],merge,flush=True)

    def tick(self, permit=None, allow_empty=False):
        if self.record.get("completed"):
            return
        self.allowed()
        merge = check_pr(self.bound,self.pr.api(self.path))
        if not merge and not self.record.get("merge_attempt") and not self.record.get("hold"):
            review = None
            if getattr(self, "use_review", False):
                require(permit is None, "Cannot combine review and local merge authorization")
                review = self.read_approval()
                if review:
                    permit = dev.digest(["normal-merge-v1", self.key, self.release, allow_empty])
            if permit:
                try:
                    self.attempt(permit,allow_empty,review)
                except (ReleaseChanged, FeedbackChanged) as error:
                    # Persist the hold even if the branch or comments later revert.
                    self.record["hold"] = dict(at=utc(), reason=str(error))
                    self.log.save()
                    print(utc(), error, "Observing for a manual merge only.", flush=True)
                merge = check_pr(self.bound,self.pr.api(self.path))
        if merge:
            self.finish(merge)
        else:
            require(not self.record["pending"],"Previously verified merge no longer visible")
            status = "waiting for manual merge" if self.record.get("hold") else "waiting for merge"
            self.record.update(checked=utc(), status=status)
            self.log.save()

    def watch(self,key,permit,allow_empty, use_review=False):
        require(not (permit and getattr(self, "rule", None)), "Local grants disabled for GitHub review jobs")
        require(key == (self.review_key(allow_empty) if use_review else self.key),
                "Different PR, ticket, release or review policy")
        self.use_review = use_review
        if self.record.get("completed"):
            return
        start = datetime.now(timezone.utc)
        delay = 60
        self.record.update(started=utc(),scope=self.bound,
                           review_policy=self.rule if use_review else None)
        self.log.save()
        print(utc(),"Monitoring",self.bound["url"],"into",self.bound["target"],flush=True)
        local_stop = self.folder/"merge-lock"/"stop"
        while not self.stop.exists() and not local_stop.exists() and not self.record.get("completed"):
            try:
                if (datetime.now(timezone.utc)-start).total_seconds() >= 900:
                    permit = None
                self.tick(permit,allow_empty)
                delay = 60
            except (TemporaryReadError,subprocess.CalledProcessError,subprocess.TimeoutExpired,
                    queue.Empty,ConnectionError) as error:
                print(utc(),"Transient check failure",type(error).__name__,flush=True)
                delay = min(300,delay*2)
            if not self.record.get("completed"):
                board_monitor.wait(local_stop,delay)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("name")
    cli.add_argument("--done-stage","--done-list",required=True,help="Provider ID of the Done stage")
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview",action="store_true")
    mode.add_argument("--watch")
    authority = cli.add_mutually_exclusive_group()
    authority.add_argument("--approve-merge")
    authority.add_argument("--github-review", action="store_true",
                           help="Merge only after the configured human approves this exact GitHub revision")
    cli.add_argument("--allow-no-checks",action="store_true")
    args = cli.parse_args()
    require(re.fullmatch("[a-zA-Z0-9_-]+",args.name) and not (args.preview and args.approve_merge),
            "Invalid monitor arguments")
    stop = project.board_lock()/"stop"
    require(not stop.exists(),"Stop requested")
    with board_monitor.exclusive(project.HOME/"evidence"/args.name/"merge-lock"):
        job = MergeMonitor(args.name,stop,args.done_stage)
        if args.preview:
            print(json.dumps(job.preview(args.allow_no_checks, args.github_review)),flush=True)
        else:
            job.watch(args.watch,args.approve_merge,args.allow_no_checks,args.github_review)


if __name__ == "__main__":
    try:
        main()
    except ReadError as error:
        sys.exit(str(error))

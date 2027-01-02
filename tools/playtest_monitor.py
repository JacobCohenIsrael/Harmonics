"""Watch a published handoff independently of its expired worker shift."""
import argparse
import json
import queue
import re
import subprocess
import sys
from types import SimpleNamespace

import acceptance_checks
import board_monitor
import development as dev
import playtest_feedback as feedback
import playtest_handoff as delivery
import worker_roles
from board_connections import ReadError, TemporaryReadError, require
from board_job import private_file
from development_accept import Acceptance
from development_shift import grant_key
from pilot_pr import Draft
from stage_flow import Journal, utc
from ticket_board import field, stage_key


def ensure_commit(pr, sha):
    require(isinstance(sha,str) and re.fullmatch("[0-9a-f]{40}", sha), "Invalid release ref")
    try:
        pr.git("cat-file", "-e", sha+"^{commit}")
    except subprocess.CalledProcessError:
        require(pr.git("remote", "get-url", "origin") == pr.origin, "Unexpected release remote")
        pr.git("fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
               "--refmap=", "origin", sha)


def qa_prose(before, after):
    """Allow only text replacements at existing manual test instructions."""
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "Duplicate QA field")
        return obj

    def parse(raw):
        require(len(raw) <= 4_000_000, "Oversized QA document")
        try:
            data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)
        except (ValueError, RecursionError):
            raise ReadError("Invalid QA document") from None
        require(type(data) is dict and type(data.get("cases")) is list and data["cases"],
                "Missing QA cases")
        seen = set()
        for case in data["cases"]:
            require(type(case) is dict and type(case.get("id")) is str and case["id"].strip()
                    and case["id"] not in seen, "Invalid QA case identity")
            seen.add(case["id"])
        return data

    left, right = parse(before), parse(after)
    for old, new in zip(left["cases"],right["cases"]):
        for field in ("steps","lookFor","pass"):
            if field not in old or field not in new or old[field] == new[field]:
                continue
            a,b = old[field],new[field]
            if field == "pass":
                a,b = [a],[b]
            require(type(a) is list and type(b) is list and len(a) == len(b),
                    "QA step structure changed")
            for source, target in zip(a,b,strict=True):
                require(type(source) is str and type(target) is str and target.strip()
                        and "<" not in re.sub(r"</?(?:strong|em)>","",target),
                        "Expected QA prose or simple emphasis")
            new[field] = old[field]
    require(json.dumps(left,sort_keys=True,allow_nan=False) == json.dumps(right,sort_keys=True,allow_nan=False),
            "QA document changed outside existing test instructions")


def check_release(pr, current, *, previous=None, initial=False, protected=(), qa_cases=None, docs="Docs"):
    """Compare exact trees. Do not update a tracking ref, branch, index or checkout."""
    previous = previous or pr.base
    ensure_commit(pr, current)
    if previous == current:
        return 0
    require(pr.git("merge-base", previous, current) == previous, "Release history diverged")
    raw = pr.run("git","diff","--raw","--no-ext-diff","--no-textconv","--no-renames",
                 "--ignore-submodules=none","-z",previous,current,"--")
    fields = raw.split(b"\0")
    require(fields.pop() == b"" and len(fields)%2 == 0, "Incomplete release diff")
    protected = {path.casefold() for path in protected}
    for meta, name in zip(fields[::2],fields[1::2],strict=True):
        path = name.decode()
        old, new, _, _, kind = meta.split()
        regular = (old, new, kind) in {
            (b":100644",b"100644",b"M"), (b":000000",b"100644",b"A"),
            (b":100644",b"000000",b"D")}
        doc = path.startswith(docs+"/") and path.endswith(".md")
        if path == qa_cases:
            require(regular and kind == b"M" and path.casefold() not in protected,
                    "Expected an unprotected, existing QA document")
            qa_prose(*(pr.run("git","cat-file","blob",sha+":"+path) for sha in (previous,current)))
            continue
        # Preserve the original policy for a previously authorized starting point only.
        require(regular and ((initial and path == "AGENTS.md") or
                             (doc and path.casefold() not in protected)),
                "Release contains non-document changes or protected inputs. Reverify before accepting")
    return len(fields)//2


def original_release(path, base, supplied):
    prior = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if supplied:
        require(prior and prior.get("anchor",supplied) == supplied,
                "The original release is only for resuming a matching older journal")
    return prior.get("anchor",supplied or base)


def docs_folder(pr, info):
    """The configured folder, or the project's own top-level docs folder with its exact name."""
    if "docs_folder" in info:
        return info["docs_folder"]
    found = [name for name in pr.git("ls-tree","-d","--name-only",pr.base).splitlines() if name.casefold() == "docs"]
    require(len(found) < 2, "Set docs_folder. This project has more than one")
    return found[0] if found else "Docs"


class Monitor(Acceptance):
    """Separate capability for feedback only. No worker renewal, launch, PR or branch writes."""

    def __init__(self, name, stop, waiver, original=None, qa_cases=None):
        self.info = info = private_file("stations",name)
        super().__init__(name,stop)
        require({k:v for k,v in self.p.items() if k not in ("issued","expires")} == info["job"]
                and info["destination"] == "Ready to Merge", "Station job or destination changed")
        s = self.s
        require(self.flow.complete and s.get("delivery") and s.get("draft",{}).get("confirmed")
                and "handoff" in s["consumed"] and "accept" not in s["consumed"]
                and not any(s.get(x) for x in ("inflight","pending","running","accepted","halted"))
                and s["reviewed"]["patch"] == s["patch"] and s["reports"][-1]["result"] == "pass",
                "Expected a reviewed, published, unaccepted handoff without interrupted operations")
        self.pr = Draft(self,info)
        self.note = note = s["delivery"]
        require(note["tester"] == field(info,"tester",note["author"]) and
                (not waiver or note["tester"] == note["author"]),
                "Unexpected tester or unavailable waiver authority")
        self.board.check_member(note["tester"])
        self.waiver = waiver
        acceptance_checks.of(self.p)
        worker_roles.feedback_reader(self.p)
        self.receipt = s["draft"]
        path = self.folder/"playtest-monitor.json"
        anchor = original_release(path, self.pr.base, original)
        self.entry = self.gate_entry()
        self.key = dev.digest(["playtest-monitor-v1",info,self.p,self.entry,self.receipt,anchor,
                               note,s["reviewed"],waiver])
        self.log = Journal(path, self.key)
        self.record = self.log.state
        self.record["anchor"] = anchor
        # Releases that change only Markdown in this folder keep the tested revision valid.
        self.docs = docs_folder(self.pr,info)
        require(isinstance(self.docs,str) and re.fullmatch(r"[\w-]+(?:/[\w-]+)*",self.docs), "Invalid documentation folder")
        require(qa_cases is None or re.fullmatch(re.escape(self.docs)+r"/(?:[\w-]+/)*[\w-]+\.json",qa_cases),
                "Expected a relative QA case document in the documentation folder")
        self.qa_cases = qa_cases
        self.watch_key = dev.digest(["playtest-review-v4",self.key,qa_cases])
        self.armed = False
        self.protected = set(self.p["files"] + self.p["context"])
        self.protected.update(self.p.get("design",{}).get("approved",{}).get("files",{}))
        check_release(self.pr,anchor,initial=True,docs=self.docs)
        self.release = self.record.get("release",anchor)
        if self.release != anchor:
            check_release(self.pr,self.release,previous=anchor,protected=self.protected,qa_cases=self.qa_cases,docs=self.docs)
        self.refresh_release()

    def refresh_release(self):
        current = self.release_head()
        if current == self.release:
            return
        count = check_release(self.pr,current,previous=self.release,protected=self.protected,qa_cases=self.qa_cases,docs=self.docs)
        require(self.pr.git("merge-base",current,self.receipt["head"]) == self.pr.base,
                "Release and tested branch no longer share the reviewed base")
        if self.release_head() != current:
            raise TemporaryReadError("Release moved again during the comparison")
        self.record.setdefault("release_updates",[]).append(
            dict(previous=self.release,head=current,documents=count,at=utc()))
        self.record["release"] = self.release = current
        print(utc(),"Verified documentation update",current[:12],count,"paths",flush=True)

    def allowed(self):
        # This process never calls the development pipeline. Its own binding survives shift expiry.
        require(not self.stop.exists() and not (self.folder/"revoked").exists() and not self.s["halted"]
                and private_file("stations", self.name) == self.info
                and private_file("development", self.name) == self.p
                and json.loads(self.j.path.read_text(encoding="utf-8")) == self.s
                and self.board.watched(),
                "Playtest monitor stopped or private job changed")

    def release_head(self):
        return self.pr.api("/branches/"+self.pr.target)["commit"]["sha"]

    def validate(self, source):
        ticket = super().validate(source)
        require(ticket["url"] == field(self.info,"ticket_url"), "Unexpected ticket address")
        return ticket

    def read(self):
        ticket = self.validate(self.route["gate"])
        return ticket, delivery.eligible(self,self.entry,ticket)

    def same_member(self):
        """The connection's account can change while this runs, so ask before every write."""
        require(self.board.member() == self.note["author"], "Board account changed")

    def pinned(self, items):
        require(self.gate_entry() == self.entry, "Playtesting was restarted")
        self.same_member()
        # A moving target invalidates the pending plan. Repoll before issuing any write.
        if self.release_head() != self.release:
            raise TemporaryReadError("Release moved during feedback verification")
        delivery.verify_draft(self,self.receipt,verified_release=self.release,
                              require_draft=not self.s.get("review_ready"))
        if self.release_head() != self.release:
            raise TemporaryReadError("Release moved during draft verification")
        if self.read()[1] != items:
            raise TemporaryReadError("Feedback changed during verification")

    def inspect(self, args):
        # Called again by Acceptance.accept after the Docker coordinator's decision.
        decision = self.record["decision"]
        require(self.armed and decision["action"] == "approve" and decision["intent"] == "approve"
                and decision["digest"] == dev.digest([self.key,self.approved_items])
                and args.checks == self.accepts.complete(decision)
                and all(v == "passed" or (self.waiver and v == "waived") for v in args.checks.values())
                and not self.record.get("rework"), "Missing playtest authorization")
        self.pinned(self.approved_items)
        return self.verdict(args)

    def verdict(self, args):
        return dict(pr_action="ready-for-review",pr=self.receipt["url"],head=self.receipt["head"],base=self.pr.target,
                    patch=self.s["patch"],entry=self.entry,destination=args.destination,
                    human=args.human,**{stage_key(self.p):args.stage_id},**self.accepts.pack(args.checks),
                    evidence=self.s["reviewed"]["evidence"],feedback=self.record["decision"]["digest"],
                    release=self.release)

    def complete_verdict(self, items, verdict):
        self.approved_items = items
        args = SimpleNamespace(repo=self.info["repo"], number=self.receipt["number"],
                               base=self.info["base_branch"], destination=self.info["destination"],
                               stage_id=field(self.info,"stage_id"), human=self.info["human"],
                               checks=self.accepts.unpack(verdict))
        preview = self.verdict(args)
        args.approve = grant_key(self.name, self.p, self.s,"accept",preview)
        self.accept(args)

    def acknowledge(self, ticket, decision):
        note = dict(author=self.note["author"],text=decision["text"])
        found = delivery.find(ticket,note)
        if not found and not decision.get("attempted"):
            require(self.armed, "No monitor grant")
            self.same_member()
            decision["attempted"] = utc()
            self.log.save()
            try:
                delivery.post(self,note["text"])
            except TemporaryReadError:
                pass
            found = delivery.find(self.read()[0],note)
        require(found and decision.get("attempted"), "Unconfirmed coordinator reply. Inspect before retrying")
        decision.update(reply=found["id"], confirmed=utc())
        self.log.save()
        print(utc(),decision["action"],"confirmed",decision["text"],flush=True)

    def tick(self):
        ticket, items = self.read()
        previous = self.record.get("decision",{})
        if previous.get("attempted") and not previous.get("reply"):
            self.acknowledge(ticket,previous)
        if not items:
            require(not previous, "Tester feedback was removed")
            return
        key = dev.digest([self.key,items])
        # An approval saved before an update is read again with the current rules. Once its board move was
        # requested, nothing is asked or sent again. Acceptance itself stops or settles that move.
        recheck = (key == previous.get("digest") and previous["action"] == "approve" and not self.s.get("running")
                   and not feedback.supported(previous,[i["text"] for i in items],self.accepts))
        if key == previous.get("digest") and not recheck:
            if previous["action"] == "approve":
                self.complete_verdict(items,previous)
            elif not previous.get("reply"):
                self.pinned(items)
                self.acknowledge(ticket,previous)
            return
        if previous:
            require([dev.digest(i) for i in items[:len(previous["hashes"])]] == previous["hashes"],
                    "Previously read feedback was edited or deleted")
        require(self.gate_entry() == self.entry, "Playtesting was restarted")
        verdict, model = feedback.interpret(items,previous.get("text"),worker_roles.feedback_reader(self.p),self.waiver,self.accepts)
        action, text = feedback.route(verdict, self.accepts, self.waiver, self.record.get("rework"))
        if self.waiver and action == "clarify" and verdict["intent"] == "approve" and text in previous.get("text",""):
            missing = [k for k,v in self.accepts.unpack(verdict).items() if v == "pending"]
            text = ("Your approval is recorded. I still need a result or an explicit waiver for " +
                    self.accepts.names(missing) + ". Please name each check you tested or want to waive.")
        if self.read()[1] != items:
            print(utc(),"Additional feedback arrived. Reassessing on next poll.",flush=True)
            return
        if action != "approve":
            sample, plan = self.show_gate(dict(destination=self.info["destination"],stage_id=field(self.info,"stage_id")),action)
            require(plan["sample"] == sample["sample"] and plan["ticket"] == sample["ticket"]
                    and plan["receipts"] == sample["receipts"] and plan["status"] == action
                    and plan["current"] == self.route["gate"], "Coordinator did not confirm feedback route")
        if action != "approve":
            self.pinned(items)
        decision = dict(verdict,action=action,digest=key,hashes=[dev.digest(i) for i in items],
                        ids=[i["id"] for i in items],at=utc(),interpreter=model,head=self.receipt["head"])
        if action == "revise":
            self.record["rework"] = dict(status="needs_worker_grant",head=self.receipt["head"],
                                         comments=decision["ids"],revision=key)
        if text:
            decision["text"] = (delivery.SIGN + " **Playtesting** · " + self.receipt["head"][:12] +
                                "\n\n" + text + "\n\nFeedback reference " + key[:10])
        if previous:
            self.record.setdefault("history",[]).append(previous)
        self.record["decision"] = decision
        self.log.save()
        if action == "approve":
            self.complete_verdict(items,decision)
        else:
            ticket, current = self.read()
            if current == items:
                self.acknowledge(ticket, decision)

    def watch(self, key):
        require(key == self.watch_key, "Feedback authorization does not match this handoff")
        self.armed = True
        self.log.save()
        delay = 60
        while not self.stop.exists() and not self.s.get("accepted"):
            self.allowed()
            try:
                self.refresh_release()
                self.tick()
                delay = 60
                self.record.update(checked=utc(),accepted=self.s.get("accepted"))
                self.log.save()
            except (TemporaryReadError, queue.Empty, subprocess.TimeoutExpired, ConnectionError) as exc:
                require(not self.s.get("running"), "Uncertain transition. Inspect the move before resuming")
                print(utc(),"Temporary read failure",type(exc).__name__,"retry in",delay,flush=True)
                board_monitor.wait(self.stop,delay)
                delay = min(300,delay*2)
                continue
            if not self.s.get("accepted"):
                board_monitor.wait(self.stop,delay)


def follow_key(job, done, allow_empty):
    if not done:
        require(not allow_empty, "Use an explicit GitHub review handoff for the checks exception")
        return job.watch_key
    import github_review
    rule = github_review.policy(job.info)
    job.board.check_id(done)
    require(rule and job.receipt.get("github_review") == rule
            and done not in job.stages.values() and done != field(job.info,"stage_id"),
            "Expected a bot-authored PR and separate Done stage")
    return dev.digest(["playtest-then-github-v1", job.watch_key, rule, done, allow_empty])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--allow-waiver",action="store_true")
    parser.add_argument("--github-review-done-stage", "--github-review-done-list", metavar="STAGE_ID",
                        help="Continue with a native GitHub review watch after playtest acceptance")
    parser.add_argument("--allow-no-checks",action="store_true")
    parser.add_argument("--qa-cases", help="Allow only manual test prose edits in this Docs JSON file")
    parser.add_argument("--original-release", help="First release SHA of a legacy playtest journal")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--preview",action="store_true")
    modes.add_argument("--watch",metavar="DIGEST")
    args = parser.parse_args()
    require(re.fullmatch("[a-zA-Z0-9_-]+",args.name), "Invalid job")
    import project
    directory = project.board_lock()
    require(not (directory/"stop").exists(), "Board monitor stop is set")
    with board_monitor.exclusive(directory) as stop:
        job = Monitor(args.name,stop,args.allow_waiver,args.original_release,args.qa_cases)
        done = args.github_review_done_stage
        key = follow_key(job, done, args.allow_no_checks)
        if args.preview:
            _, items = job.read()
            job.pinned(items)
            print(json.dumps(dict(card=field(job.info,"ticket_url"),pr=job.receipt["url"],head=job.receipt["head"],
                                  release=job.release,eligible=len(items),allow_waiver=job.waiver,
                                  destination=job.info["destination"],
                                  interpreter=worker_roles.feedback_reader(job.p),qa_cases=job.qa_cases,key=key,
                                  github_review=job.info.get("github_review") if done else None,
                                  done=done,allow_empty=args.allow_no_checks)))
        else:
            print(utc(),"Watching",field(job.info,"ticket_url"),flush=True)
            require(key == args.watch, "Unexpected playtest or GitHub approval policy")
            job.watch(job.watch_key)
    if not args.preview and done and job.s.get("accepted") and not stop.exists():
        from merge_monitor import MergeMonitor
        with board_monitor.exclusive(project.HOME/"evidence"/args.name/"merge-lock"):
            watcher = MergeMonitor(args.name, stop, done)
            require(watcher.info == job.info and watcher.s == job.s and watcher.p == job.p,
                    "Accepted station changed before GitHub review")
            watcher.watch(watcher.review_key(args.allow_no_checks), None, args.allow_no_checks, True)


if __name__ == "__main__":
    try:
        main()
    except ReadError as error:
        sys.exit(str(error))

"""Fast-forward a reviewed linked checkout, preserving the operator's original job and grants."""
import json
import os
from pathlib import Path

from board_connections import require
import development as dev
import automatic_draft
from development_shift import consume, grant_key
from stage_flow import utc


def checkpoint(job):
    s = job.s
    handed = job.flow.complete
    require((handed or len(job.flow.events)==2) and s.get("applied") and s.get("proposal")
            and {"implement","apply","review"} <= set(s["consumed"])
            and ("handoff" in s["consumed"]) == handed
            and not any(s.get(k) for k in ("running","pending","inflight","halted","draft","accepted")),
            "Expected review or a previous handoff without publication or uncertain operations")
    return dev.digest(["resume-playtesting", job.info, job.p, s])


def paths(job, head):
    pr, old = job.pr, job.pr.base
    # No tags, local tracking ref updates, checkout switches, stashes or conflict resolution.
    pr.git("fetch","--no-tags","--no-write-fetch-head","--no-recurse-submodules","--refmap=","origin",head)
    require(pr.git("merge-base",old,head) == old, "Release history diverged. Inspect the branch locally")
    raw = pr.run("git","diff","--no-ext-diff","--no-renames","--name-only","-z",old,head,"--")
    changed = set(raw.decode().split("\0")) - {""}
    protected = set(job.p["files"]) | dev.permitted_background(pr.root, job.p)
    protected.update(job.p.get("design",{}).get("approved",{}).get("files",{}))
    require(not {p.casefold() for p in protected}.intersection(p.casefold() for p in changed),
            "Release overlaps the task, design dependencies or preserved changes. Manual reconciliation required")
    require(not any(Path(p).name.lower() in (".gitattributes",".gitmodules") for p in changed),
            "Checkout rules changed. Inspect the release locally")
    return changed


def advance(job, head):
    checkpoint(job)
    pr, s, ui = job.pr, job.s, job.ui
    require(not s.get("playtest_pid") and job.checks.idle(pr.root),
            "Close the playtest session and inspect the checkout before synchronization")
    require(s.get("reviewed") and s["verified"] == s["reviewed"]["evidence"] == job.checks.evidence(s)
            and dev.hashes(job.checkout.snapshot()) == s["reviewed"]["source"] == s["updated"]
            and s["reports"][-1]["result"] == "pass", "Changed review inputs before synchronization")
    ui.event("Checking release " + head[:12] + " · previous draft decision invalid", mode="working",
             gate=None, can_playtest=False, draft_body="")
    changed = paths(job,head)
    job.validate(job.publication_stage())
    require(pr.release_head() == head and dev.hashes(job.checkout.snapshot()) == s["updated"],
            "Release or checkout changed during synchronization")
    old = pr.base
    archive = job.folder/("pre-sync-"+old)
    archive.mkdir(mode=0o700,exist_ok=False)
    dev.atomic(archive/"state.json", job.j.path.read_bytes())
    dev.atomic(archive/"activity.json", ui.snapshot())
    sync = dict(previous=old, head=head, started=utc(), phase="moving", count=len(changed),
                changed_context=sorted(changed.intersection(job.p["context"])),
                docs_only=all(p.lower().endswith(".md") for p in changed),
                prior=s["reviewed"], report=s["reports"][-1])
    # Record intent before changing HEAD. An interrupted fast-forward needs inspection.
    s.update(release_sync=sync, running="release-sync")
    job.j.save()
    job.allowed()
    pr.git("merge","--ff-only","--no-edit","--no-autostash","--no-overwrite-ignore", head)
    checkout = dev.Checkout(dict(job.p,base=head))
    updated = dev.hashes(checkout.snapshot())
    require(all(updated[n] == s["updated"][n] for n in updated if n not in sync["changed_context"]),
            "Task changes did not survive release synchronization intact")
    for name in (*job.checks.outputs,"review.json"):
        path = job.folder/name
        if path.exists():
            require(path.is_file() and not path.is_symlink(), "Unexpected verification artifact")
            os.replace(path,archive/name)
    job.checkout, pr.base = checkout, head
    s.update(updated=updated, running=None)
    s.pop("reviewed")
    s.pop("verified")
    s["reports"] = s["reports"][:1]
    sync["phase"] = "verify"
    job.j.save()
    ui.images.pop("/after",None)
    ui.event(f"Fast-forwarded {old[:12]} → {head[:12]} · {len(changed)} files · repeating verification",
             base=head, after=None, comparison="", results=s["reports"])


def inputs(job):
    state = job.s
    job.validate(job.publication_stage())
    current = dev.hashes(job.checkout.snapshot())
    evidence = job.checks.evidence(state)
    baseline = job.checks.baseline()
    require(current == state["updated"] and evidence == state["verified"]
            and all(state["original"][k] == v for k, v in baseline.items())
            and dev.digest((job.folder/"change.diff").read_text(encoding="utf-8")) == state["patch"],
            "Inputs changed after release verification")
    job.checks.unchanged(state)
    return dict(baseline, source=current, patch=state["patch"], evidence=evidence, base=job.pr.base)


def finish(job):
    checkpoint(job)
    s, ui = job.s, job.ui
    sync = s["release_sync"]
    require(sync["head"] == job.pr.base and sync["phase"] in ("verify","review","complete"),
            "Inspect interrupted synchronization")
    if sync["phase"] == "complete":
        require(s.get("reviewed") and s["reviewed"].get("base") == job.pr.base, "Missing release review")
        return
    if sync["phase"] == "verify":
        job.validate(job.publication_stage())
        job.checks.verify(job, False)
        job.host.close()
        s["verified"] = job.checks.evidence(s)
        sync["phase"] = "review"
        job.j.save()
    verified = inputs(job)
    prior = sync["prior"]
    # Compare what the reviewer saw, not how often verification ran.
    same = (sync["docs_only"] and prior["source"] == verified["source"]
            and prior["patch"] == verified["patch"]
            and job.checks.same_result(prior["evidence"], verified["evidence"]))
    if same:
        ui.event("Documentation only · reviewer inputs unchanged · retaining original verdict")
        s["reviewed"] = verified
        report = sync["report"]
        sync["review"] = "unchanged"
    else:
        op = "review@" + job.pr.base
        key = grant_key(job.name, job.p, s,op,verified)
        changed = ", ".join(sync["changed_context"]) or "release or verification inputs"
        if not automatic_draft.authorize(job,"review",key):
            ui.ask("Authorize a fresh independent review?", "Approve review",
                   "Changed on " + job.pr.base[:12] + " · " + changed + ". " + job.workers[1]["actor"] + " receives the updated scoped files, "
                   "existing patch and new test count without tools. Publication is separate.", key)
        require(inputs(job) == verified, "Review changed after approval")
        job.pr.remote()
        job.allowed()
        consume(job.j,op,key,key)
        job.approved = verified
        report = job.review_revision(job.publication_stage())
        s["running"] = None
        sync["review"] = "fresh"
    s["reports"].append(report)
    sync.update(phase="complete", finished=utc())
    job.j.save()
    job.checks.comparison(s)
    ui.event("Synchronized release verified · review passed",job.publication_step(),results=s["reports"])

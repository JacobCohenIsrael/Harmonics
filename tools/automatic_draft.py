"""Single-job, single-use authorization for review followed by private draft delivery."""
import json

from board_connections import require
import development as dev
from development_shift import deadline
from stage_flow import Journal, utc
from trello_drill import private_file
import project
import worker_roles


def scope(name, info, p, state):
    base = state.get("release_sync",{}).get("head",p["base"])
    return dict(operation="review-then-private-draft-v1", job=name, config=dev.digest(info),
                profile=dev.digest(p), card=p["card"], repository=info["repo"], target=info["base_branch"],
                base=base, branch=p["branch"], reviewer=worker_roles.resolve(p)[1], patch=state["patch"],
                serialized=state.get("serialized"), source=state["updated"], evidence=state["verified"],
                expires=p["expires"])


def preview(name, info):
    p = private_file("development",name)
    folder = project.HOME/"evidence"/name
    require(private_file("stations",name)==info and
            p==dict(info["job"],issued=p["issued"],expires=p["expires"]) and
            deadline(p["issued"])<=0<deadline(p["expires"])<=3600 and not (folder/"revoked").exists(),
            "Expected an active unchanged shift")
    s = Journal(folder/"state.json",p).state
    sync = s.get("release_sync")
    initial = not sync and len(s["events"])==1 and set(s["consumed"])=={"implement","apply"}
    repeat = (sync and sync["phase"]=="review" and len(s["events"]) in (2,3)
              and len(s["reports"])==1 and "review" in s["consumed"]
              and "review@"+sync["head"] not in s["consumed"])
    require((initial or repeat) and s.get("applied") and s.get("verified") and
            all(e.get("confirmed") for e in s["events"]) and
            not any(s.get(k) for k in ("running","pending","inflight","halted","reviewed","automatic_draft",
                                        "draft","delivery","accepted","playtest_pid")),
            "Expected an unused, verified review checkpoint")
    bound = scope(name,info,p,s)
    require(dev.hashes(dev.Checkout(dict(p,base=bound["base"])).snapshot())==bound["source"]
            and dev.evidence(folder,p)==bound["evidence"]
            and dev.digest((folder/"change.diff").read_text(encoding="utf-8"))==bound["patch"],
            "Review inputs changed")
    if "design" in p:
        import design_handoff as design
        design.verify(p)
        require(dev.digest((folder/"serialized.diff").read_text(encoding="utf-8"))==bound["serialized"]
                and dev.digest(design.exact(s["proposal"],p["design"]))==bound["patch"],
                "Design settings changed")
    return dev.digest([bound,s]),bound,s


def arm(job, approval):
    key,bound,state = preview(job.name,job.info)
    require(key==approval and job.s==state and bound["base"]==job.pr.base,"Automatic delivery scope changed")
    job.allowed()
    job.validate(job.publication_stage() if job.s.get("release_sync") else job.names[2])
    job.pr.remote()
    job.allowed()
    job.auto_scope = bound
    job.s["automatic_draft"] = dict(checkpoint=key,scope=dev.digest(bound),armed=utc())
    job.j.save()
    job.ui.event("Authorized once · independent review then private draft and Trello evidence", mode="working")


def authorize(job, kind, key, preview=None):
    bound = getattr(job,"auto_scope",None)
    if bound is None:
        return False
    job.allowed()
    s = job.s
    receipt = s["automatic_draft"]
    require(bound==scope(job.name,job.info,job.p,s) and dev.digest(bound)==receipt["scope"]
            and job.pr.base==bound["base"] and not s.get("draft") and not s.get("delivery")
            and not s.get("running") and not receipt.get(kind), "Automatic delivery scope changed or spent")
    if kind=="review":
        require(not s.get("reviewed"),"Review already performed")
    else:
        op = "review@"+job.pr.base if s.get("release_sync") else "review"
        reports = s["reports"]
        require(kind=="publish" and receipt.get("review") and
                s["consumed"][op]["digest"]==receipt["review"]["digest"] and
                len(reports)==2 and all(r["result"]=="pass" for r in reports) and
                reports[-1]["actor"]==bound["reviewer"]["actor"] and
                reports[-1]["session"] != reports[0]["session"] and
                all(reports[-1][k]==bound["reviewer"][k] for k in ("model","effort")) and
                json.loads((job.folder/"review.json").read_bytes())=={"verdict":"pass","findings":[]} and
                s["reviewed"]["source"]==bound["source"] and s["reviewed"]["evidence"]==bound["evidence"] and
                s["reviewed"]["patch"]==bound["patch"] and dev.digest(preview)==key and
                preview["review"]==s["reviewed"] and preview["base"]==bound["base"] and
                preview["config"]==bound["config"] and preview["handoff"]==job.handoff_preview(),
                "A clean matching independent review is required for publication")
    receipt[kind] = dict(at=utc(),digest=key)
    job.j.save()
    job.ui.event("Authorized review started" if kind=="review" else
                 "Review passed · publishing the authorized private draft",mode="working")
    return True

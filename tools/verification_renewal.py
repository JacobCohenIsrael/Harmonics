"""Local operator renewal for an expired, already-applied station job."""
from datetime import datetime, timedelta, timezone
import json

from board_connections import require
import development as dev
import project
from stage_flow import Journal, route_names
from trello_drill import private_file


def eligible(state, policy):
    names = route_names(policy["route"])
    require(state.get("proposal") and state.get("applied") and state.get("implementation")
            and set(state.get("consumed", {})) == {"implement", "apply"}
            and not any(state.get(k) for k in ("halted", "pending", "running", "inflight", "station",
                                               "verified", "reviewed", "draft", "accepted"))
            and len(state["events"]) == 1 and state["events"][0].get("confirmed")
            and state["events"][0]["source"] == names[1] and state["events"][0]["target"] == names[2],
            "Renewal requires an applied, unverified patch with no uncertain operation")


def preview(name, info, policy):
    folder = project.HOME/"evidence"/name
    expiry = datetime.fromisoformat(policy["expires"])
    require(datetime.fromisoformat(policy["issued"]) < expiry <= datetime.now(timezone.utc)
            and private_file("development", name) == policy and private_file("stations", name) == info
            and policy == dict(info["job"], issued=policy["issued"], expires=policy["expires"])
            and not any((folder/f).exists() for f in ("revoked","after.png","after.txt","tests.json")),
            "Expected an expired, unchanged shift without verification results")
    state = Journal(folder/"state.json", policy).state
    eligible(state, policy)
    require(dev.digest((folder/"change.diff").read_text(encoding="utf-8")) == state["patch"]
            and dev.digest((folder/"after.cs").read_bytes()) == info["after"]
            and dev.png(folder/"before.png") == state["original"]["before"]
            and dev.passed(folder/"baseline.json", policy["tests"]) == state["original"]["baseline_tests"]
            and dev.hashes(dev.Checkout(policy).snapshot()) == state["updated"], "Verification inputs changed")
    if "design" in policy:
        import design_handoff as design
        design.verify(policy)
        require(dev.digest(design.exact(state["proposal"], policy["design"])) == state["patch"]
                and dev.digest((folder/"serialized.diff").read_text(encoding="utf-8")) == state["serialized"],
                "Selected treatment or serialized patch changed")
    return dev.digest(["resume-verification", name, info, policy, state, 3600]), state


def handoff_preview(name, info, policy):
    folder = project.HOME/"evidence"/name
    require(datetime.fromisoformat(policy["issued"]) < datetime.fromisoformat(policy["expires"]) <= datetime.now(timezone.utc)
            and private_file("development",name) == policy and private_file("stations",name) == info
            and policy == dict(info["job"], issued=policy["issued"],expires=policy["expires"])
            and not (folder/"revoked").exists(), "Expected an expired, unchanged station profile")
    s = Journal(folder/"state.json",policy).state
    names = route_names(policy["route"])
    n = len(s["events"])
    require(n in (2,3) and all(e.get("confirmed") and (e["source"],e["target"])==(names[i+1],names[i+2])
                               for i,e in enumerate(s["events"]))
            and {"implement","apply","review"} <= set(s["consumed"])
            and ("handoff" in s["consumed"]) == (n==3) and s.get("applied") and s.get("proposal")
            and not any(s.get(k) for k in ("pending","halted","inflight","running","draft","accepted","delivery")),
            "Cannot renew an uncertain or published handoff")
    sync = s.get("release_sync",{})
    base = sync.get("head", policy["base"])
    require((not sync or sync["phase"] in ("review","complete")) and
            (s.get("reviewed") or sync.get("phase")=="review") and
            dev.hashes(dev.Checkout(dict(policy,base=base)).snapshot()) == s["updated"]
            and dev.digest((folder/"change.diff").read_text(encoding="utf-8")) == s["patch"]
            and dev.evidence(folder,policy) == s["verified"], "Handoff revision or evidence changed")
    if "design" in policy:
        import design_handoff as design
        design.verify(policy)
        require(dev.digest((folder/"serialized.diff").read_text(encoding="utf-8")) == s["serialized"],
                "Serialized changes no longer match")
    return dev.digest(["resume-handoff",name,info,policy,s,3600]),s


def renew(name, info, policy, key, *, handoff=False):
    """Under the station lock. Preserve receipts and change only the time window and journal binding."""
    expected, state = (handoff_preview if handoff else preview)(name, info, policy)
    require(expected == key, "Renewal preview changed")
    folder = project.HOME/"evidence"/name
    profile = project.HOME/"development"/(name+".json")
    archive = folder/("renewal-"+expected)
    archive.mkdir(mode=0o700, exist_ok=False)
    dev.atomic(archive/"profile.json", profile.read_bytes())
    for file in ("state.json", "activity.json", "after-compile.json", "after-compiler-state.json"):
        if (folder/file).exists():
            dev.atomic(archive/file, (folder/file).read_bytes())
    require(json.loads((archive/"profile.json").read_text(encoding="utf-8-sig")) == policy
            and Journal(archive/"state.json", policy).state == state and not (folder/"revoked").exists(),
            "Checkpoint changed while archiving")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    renewed = dict(policy, issued=now.isoformat(), expires=(now+timedelta(hours=1)).isoformat())
    journal = Journal(archive/"renewed-state.json", renewed)
    updated = dict(state, binding=journal.state["binding"])
    updated["renewals"] = state.get("renewals", []) + [dict(at=renewed["issued"], expires=renewed["expires"],
        operation="resume-handoff" if handoff else "resume-verification", previous=state["binding"], checkpoint=expected, patch=state["patch"])]
    journal.state = updated
    journal.save()
    # If the process dies between these atomic replacements Journal refuses the mismatched pair.
    dev.atomic(folder/"state.json", (archive/"renewed-state.json").read_bytes())
    try:
        dev.atomic(profile, json.dumps(renewed).encode())
    except OSError:
        dev.atomic(folder/"state.json", (archive/"state.json").read_bytes())
        raise
    return renewed, updated

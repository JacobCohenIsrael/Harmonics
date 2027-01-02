"""A selected, typed UI preset. Workers can propose data only. The local station owns the writer."""
import difflib
import json
import re
import time

import development as dev
import unity_evidence
from board_connections import require
from design_station import Study, SLOTS
from ticket_board import field
from unity_station import editor
import worker_roles


def selected(policy):
    spec = policy["design"]
    study = Study(spec["study"])
    folder = study.folder
    data = study.options()
    board, ticket, _ = study.place()
    receipt = json.loads((folder/"selection.json").read_bytes())
    renders = json.loads((folder/"renders.json").read_bytes())
    slot = receipt["choice"]
    require(slot in SLOTS and receipt["permission"] == "preference-only" and
            receipt["binding"] == dev.digest([data, renders]) and
            renders["options"] == dev.digest(data) and study.images() == renders["images"] and
            receipt["card"] == field(study.p,"ticket") and receipt["base"] == study.p["base"] == policy["base"] and
            board.scope_of(study.p) == board.scope_of(policy) and ticket == field(policy,"ticket") and study.p["worktree"] == policy["worktree"] and
            study.p["title"] == policy["title"] and study.p["description"] == policy["description"] and
            not (folder/"revoked").exists(), "Selection does not belong to this task and revision")
    style = dict(data["options"][slot])
    rows = [row for row in renders["checks"] if row["key"].startswith(slot)]
    require(len(rows) == 2 and rows[0]["pointSize"] == rows[1]["pointSize"], "Unexpected design sizes")
    style["size"] = rows[0]["pointSize"]
    require(style == receipt["style"] and style["size"] <= data["options"][slot]["size"],
            "Rendered style and choice disagree")
    values = {k:style[k] for k in ("size","ink","panel","bold")}
    values["sprite"] = spec["sprites"][slot]
    require(all(spec["sprites"][k] in study.p["files"] for k in ("original",slot)), "Unknown art")
    return dict(binding=dev.digest(receipt), slot=slot, name=style["name"], values=values,
                images={key:renders["images"][key]["sha256"] for key in
                        ("original0","original1",slot+"0",slot+"1")}, files=study.p["files"])


def verify(policy):
    spec = policy["design"]
    require(selected(policy) == spec["approved"], "Design changed since shift setup")
    independent(policy, worker_roles.resolve(policy)[1])


def independent(policy, reviewer):
    author = Study(policy["design"]["study"]).author()
    require(not worker_roles.same_model(author, reviewer),
            "The model that wrote the design options cannot review them. Assign another review model")
    worker_roles.independence(author, reviewer)


def validate_pair(folder, policy, label, raw):
    spec = policy["design"]
    choice = spec["approved"]
    key = "original" if label == "before" else choice["slot"]
    style = spec["original"] if label == "before" else choice["values"]
    rows = json.loads(raw)
    require(len(rows) == 2, "Incomplete render")
    for n,row in enumerate(rows):
        require(row["key"] == n and row["lines"] == 1 and row["clipped"] is False and row["hidden"] is True and
                row["pointSize"] == style["size"] and all(row[k] == style[k] for k in ("ink","panel","sprite","bold"))
                and unity_evidence.png(folder/(label+str(n)+".png"))["sha256"] == choice["images"][key+str(n)],
                "HUD capture differs from approved reference")


def exact(proposal, spec):
    expected = {"apply":spec["approved"]["values"]}
    require(dev.digest(proposal) == dev.digest(expected), "Worker did not reproduce the exact selected treatment")
    return json.dumps(dict(before=spec["original"], after=expected["apply"]), indent=2, sort_keys=True)


def propose(job):
    job.transition()
    job.validate(job.names[2])
    base = job.checkout.baseline()
    spec = job.p["design"]
    verify(job.p)
    require(dev.hashes(base) == job.approved["source"], "Original changed")
    request = dict(instructions='Plan a single prefab operation. Return exactly {"apply":<selected settings object>} '
                   'with the same five keys and literal values as selected. No code, paths beyond the supplied '
                   'sprite or other fields. If unsafe, return {}.', brief=job.p["brief"], current=spec["original"],
                   selected=spec["approved"]["values"], target=job.p["files"][0],
                   source={key:dev.text(base[key]) for key in job.p["context"]})
    meta, answer = job.dispatch("implementation", request)
    job.validate(job.names[2])
    require(base == job.checkout.baseline(), "Baseline changed during proposal")
    patch = exact(answer, spec)
    dev.atomic(job.folder/"change.diff", patch.encode())
    job.s.update(proposal=answer, patch=dev.digest(patch), original=job.approved, implementation=meta)


def check_diff(original, saved, allowed):
    # Serialization guard only. Live values and layout are verified separately through Unity.
    old, new = dev.text(original).splitlines(), dev.text(saved).splitlines()
    require(len(old) == len(new), "Unexpected asset structure after Unity save")
    component, seen = None, set()
    for a,b in zip(old,new):
        if a.startswith("--- "):
            component = a.split("&")[-1]
        if a == b:
            continue
        field = a.strip().split(":")[0]
        require(component in allowed and field in allowed[component] and
                re.match(r"^ +[a-zA-Z0-9_]+:", a) and a.split(":")[0] == b.split(":")[0],
                "Unity serialized changes outside the approved properties. Review locally.")
        seen.add(component)
    require(seen == set(allowed), "Unity did not apply all approved components")


def install(job, idle):
    base = job.checkout.baseline()
    spec = job.p["design"]
    key = job.p["files"][0]
    verify(job.p)
    require(dev.hashes(base) == job.approved["source"] and
            dev.digest(exact(job.s["proposal"], spec)) == job.approved["patch"], "Changed preset")
    options = dict(source=job.approved["source"])
    require(editor(job, options, "script","eval","--code",idle,"--result-only").strip() == b"false",
            "Editor busy, playing or dirty")
    job.validate(job.names[2])
    code = dev.safe_path(job.folder.resolve(),"apply.cs").read_bytes()
    require(dev.digest(code) == spec["writer"], "Local Unity writer changed")
    dev.atomic(job.folder/"original.prefab",base[key])
    raw = editor(job, options, "script","eval","--code",code.decode(),"--result-only")
    require(json.loads(raw) is True, "Unity save was not confirmed")
    saved = job.checkout.snapshot()
    require(all(saved[k] == base[k] for k in job.p["context"]), "Context changed")
    check_diff(base[key],saved[key],spec["properties"])
    diff = "".join(difflib.unified_diff(dev.text(base[key]).splitlines(True), dev.text(saved[key]).splitlines(True),
                                        "a/"+key,"b/"+key))
    dev.atomic(job.folder/"serialized.diff",diff.encode())
    job.s.update(updated=dev.hashes(saved), applied=time.time_ns(), serialized=dev.digest(diff))
    job.ui.update(serialized=diff)


def review(job, source, diff, tests):
    raw = (job.folder/"serialized.diff").read_text(encoding="utf8")
    require(dev.digest(raw) == job.s["serialized"], "Review diff changed")
    return dict(instructions='Review only. Check that the actual Unity asset diff implements the approved preset '
                'and preserves layout and behavior. The host verified exact matches to both reference images. '
                'Return {"verdict":"pass","findings":[]} or {"verdict":"changes","findings":["reason"]}.',
                brief=job.p["brief"], operation=diff, diff=raw, tests=tests,
                source={k:dev.text(source[k]) for k in job.p["context"]})

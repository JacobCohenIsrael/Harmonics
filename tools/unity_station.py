"""One native Unity worker shift for an already applied patch.

The operator approves the exact patch and the separate review scope at launch.
The command is independent of chat, holds the station lock, and exits at the
human gate. The preview script is trusted local code pinned by digest.
"""
import argparse
import json
from pathlib import Path
import re
import sys

import board_monitor
from board_connections import ReadError, require
import development as dev
import unity_evidence
from development_shift import Development, deadline, grant_key
import project
import worker_roles
from stage_flow import utc
from unity_host import UnityHost


def plan(shift, script, pid, port, test_filter):
    s = shift.s
    require(not s.get("running") and not s.get("inflight") and not s.get("pending") and
            not s.get("station") and s.get("applied") and "apply" in s["consumed"] and
            "review" not in s["consumed"] and len(shift.flow.events) == 1 and
            shift.p.get("pipeline") is True, "Expected a newly applied patch")
    require(((pid,port) == (None,None) or (pid and port and 0 < port < 65536 and pid > 0)) and re.fullmatch(r"[\w.]+", test_filter) and
            all(t.startswith(test_filter + ".") for t in shift.p["tests"]), "Invalid Editor or test filter")
    shift.validate(shift.names[2])
    require(dev.hashes(shift.checkout.snapshot()) == s["updated"] and
            unity_evidence.png(shift.folder/"before.png") == s["original"]["before"] and
            dev.digest((shift.folder/"change.diff").read_text(encoding="utf-8")) == s["patch"],
            "Files or capture changed")
    return dict(patch=s["patch"], source=s["updated"], script=dev.digest(script),
                pid=pid, port=port, test_filter=test_filter, reviewer=worker_roles.resolve(shift.p)[1],
                applied=s["applied"], before=s["original"]["before"], target=shift.route["gate"])


def editor(shift, options, *arguments):
    shift.allowed()
    def verify():
        shift.allowed()
        require(dev.hashes(shift.checkout.snapshot()) == options["source"], "Patch changed")
    verify()
    host = shift.host
    host.ensure()
    verify()
    remaining = int(deadline(shift.p["expires"])) - 5
    require(remaining > 5, "Insufficient time for Unity")
    return host.invoke(*arguments, timeout=min(300, remaining))


def run(shift, options, script, approval):
    key = grant_key(shift.name, shift.p, shift.s, "verify-and-review", options)
    if not approval:
        print(json.dumps(dict(scope=options, digest=key, expires=shift.p["expires"])))
        return
    require(key == approval and dev.digest(script) == options["script"], "Wrong station scope")
    folder = shift.folder
    target = folder/"after.png"
    require(not target.exists() and not (folder/"tests.json").exists(), "Existing evidence")
    receipt = shift.s["station"] = dict(approval=key, scope=options, started=utc())
    shift.j.save()
    print(utc(), "Running Editor tests")
    tests = editor(shift, options, "test", "run", "--mode", "editor", "--filter", options["test_filter"],
                   "--format", "json")
    dev.atomic(folder/"tests.json", tests)
    receipt["tests"] = unity_evidence.passed(folder/"tests.json", shift.p["tests"])
    shift.j.save()
    print(utc(), receipt["tests"]["count"], "tests passed. Rendering matching preview.")
    path = folder/"after.cs"
    dev.atomic(path, script)
    require(path.read_bytes() == script, "Preview script changed")
    result = editor(shift, options, "script", "eval", "--file", str(path), "--result-only")
    dev.atomic(folder/"capture.txt", result)
    receipt["evidence"] = unity_evidence.evidence(folder, shift.p)
    require(receipt["evidence"]["before"] == options["before"] and
            receipt["evidence"]["tests"] == receipt["tests"], "Evidence changed")
    shift.j.save()
    for op in ("review", "handoff"):
        inputs = shift.inputs(op)
        require(inputs["patch"] == options["patch"] and inputs["source"] == options["source"] and
                inputs["evidence"] == receipt["evidence"], "Verification changed")
        shift.execute(op, grant_key(shift.name, shift.p, shift.s, op, inputs))
    receipt["finished"] = utc()
    shift.j.save()
    print(utc(), "Stopped for human playtesting")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--filter", required=True)
    parser.add_argument("--approve")
    args = parser.parse_args()
    require(re.fullmatch("[a-zA-Z0-9_-]+", args.name), "Invalid job")
    with board_monitor.exclusive(project.HOME/"trello-reader") as stop:
        shift = Development(args.name, stop)
        script = dev.safe_path(shift.folder.resolve(), "capture-after.cs").read_bytes()
        options = plan(shift, script, None, None, args.filter)
        with UnityHost(shift.checkout.root, shift.folder, check=shift.allowed) as shift.host:
            run(shift, options, script, args.approve)


if __name__ == "__main__":
    try:
        main()
    except ReadError as error:
        sys.exit(str(error))

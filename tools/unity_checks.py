"""Optional Unity integration. The only module that connects the station to a Unity Editor."""
import json
import re

from board_connections import require
import development as dev
from project_checks import ProjectChecks
import unity_evidence as evidence
from unity_host import BUSY as IDLE, UnityHost
from unity_station import editor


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


class UnityChecks(ProjectChecks):
    """Editor tests and matched renders, verified in a batch Editor that the station owns."""
    label = "Unity"
    runtime = "Unity · GPU batch mode · managed by this station"
    acceptance = [
        dict(id="editor", label="Unity Editor", words=["editor", "pc"], description="PC/Unity Editor",
             question="Did the playtest pass in the Unity Editor", waive=""),
        dict(id="device", label="Android", words=["android", "phone"],
             description="physical Android phone, never screenshots or emulator",
             question="Did it pass on a physical Android phone",
             waive="explicitly waive Android testing for this revision", also=["unity", "physical", "device"])]
    doubtful = ("emulator",)        # An emulator run is not the physical device playtest
    evidence_dir = "Docs/QA/Screens/"
    launch = "Open Unity for playtesting"
    outputs = ("tests.json", "after.png", "after0.png", "after1.png", "after.txt", "after-compile.json",
               "after-compiler-state.json")
    archived = ("after-compile.json", "after-compiler-state.json")
    start = "start a GPU batch Editor, verify the baseline"

    def __init__(self, folder, policy):
        super().__init__(folder, policy)
        self.baseline_output = None
        self.design = "design" in policy
        # Exact published text. Existing drafts and card comments are compared with it.
        self.intro = "" if self.design else "**Workflow pilot only. Leave this draft unmerged.**\n\n"
        if "acceptance" not in policy:
            self.play = "Check the acceptance criteria on this card in the Editor and on device."
        self.apply_request = (
            ("Save the selected treatment in Unity?", "Save prefab and verify",
             "Approve one save to " + policy["files"][0] + " with the settings below. Unity will "
             "serialize the prefab, repeat the tests and compare both renders to your selection. "
             "A mismatch blocks review. No commit or push.") if self.design else
            ("Apply this patch in Unity?", "Apply and test", "Review the entire diff below. This allows "
             "the station to write those exact changes and run Unity compilation, tests and a new capture. "
             "Editor code runs on this machine. No commit or push."))

    sources = staticmethod(evidence.sources)
    background = staticmethod(evidence.background)

    @staticmethod
    def limit(policy, name):
        return 2000000 if "design" in policy and name in policy["files"] else 300000

    @staticmethod
    def dependencies(root, policy):
        for name, sha in policy.get("design", {}).get("approved", {}).get("files", {}).items():
            if name not in policy["files"]:
                require(dev.digest(dev.safe_path(root, name, 64000000, dependency=True).read_bytes()) == sha,
                        "Design dependency changed")

    def station(self, info):
        p = self.policy
        require(p.get("pipeline") is True and re.fullmatch(r"[\w.]+", info["filter"]) and
                all(t.startswith(info["filter"]+".") for t in p["tests"]), "Invalid Unity station policy")

    def prepare(self, info, ui):
        if not self.design:
            return
        import project
        import design_handoff
        design_handoff.verify(self.policy)
        spec = self.policy["design"]
        chosen = spec["approved"]
        for n in (0, 1):
            key = chosen["slot"]+str(n)
            blob = (project.HOME/"evidence"/spec["study"]/(key+".png")).read_bytes()
            require(dev.digest(blob) == chosen["images"][key], "Selected reference changed")
            ui.images["/reference"+str(n)] = blob
        ui.update(treatment=chosen["name"], preserved=list(spec["preserve"]))
        if (self.folder/"serialized.diff").exists():
            ui.update(serialized=(self.folder/"serialized.diff").read_text(encoding="utf8"))

    def host(self, root, notify, check):
        return UnityHost(root, self.folder, notify, check)

    def idle(self, root):
        return not (root/"Temp"/"UnityLockfile").exists()

    def baseline(self):
        p = self.policy
        return dict(before=evidence.png(self.folder/"before.png"),
                    baseline_tests=evidence.passed(evidence.test_file(self.folder, p, "baseline"), p["tests"]))

    def evidence(self, state):
        result = evidence.evidence(self.folder, self.policy)
        require(evidence.test_file(self.folder, self.policy, "tests").stat().st_mtime_ns >= state["applied"] and
                (self.folder/"after.png").stat().st_mtime_ns >= state["applied"], "Stale evidence")
        return result

    def same_result(self, old, new):
        # Test receipts can carry different durations. Compare the image and the test count.
        return old["after"] == new["after"] and old["tests"]["count"] == new["tests"]["count"]

    def unchanged(self, state):
        if self.design:
            import design_handoff
            design_handoff.verify(self.policy)
            require(dev.digest((self.folder/"serialized.diff").read_text(encoding="utf-8")) == state["serialized"]
                    and dev.digest(design_handoff.exact(state["proposal"], self.policy["design"])) == state["patch"],
                    "Selected treatment or serialized patch changed")

    def renewable(self, info, state):
        require(not any((self.folder/f).exists() for f in ("after.png", "after.txt", "tests.json"))
                and dev.digest((self.folder/"after.cs").read_bytes()) == info["after"]
                and all(state["original"][k] == v for k, v in self.baseline().items()),
                "Expected unchanged verification inputs without results")

    def propose(self, job, edits):
        if not self.design:
            return edits()
        import design_handoff
        return design_handoff.propose(job)

    def install(self, job, edits):
        if not self.design:
            return edits()
        import design_handoff
        return design_handoff.install(job, IDLE)

    def proposed(self, state, data):
        if not self.design:
            return super().proposed(state, data)
        import design_handoff
        design_handoff.verify(self.policy)
        require(dev.digest(design_handoff.exact(state["proposal"], self.policy["design"])) == state["patch"],
                "Design proposal changed")

    def independent(self, reviewer):
        if self.design:
            import design_handoff
            design_handoff.independent(self.policy, reviewer)

    def review_task(self, job, source, diff, count):
        if not self.design:
            return super().review_task(job, source, diff, count)
        import design_handoff
        return design_handoff.review(job, source, diff, count)

    def show(self, ui):
        for label in ("before", "after"):
            path = self.folder/(label+".png")
            if path.exists():
                ui.images["/"+label] = path.read_bytes()
                ui.update(pictures=True, **{label: dict(size=evidence.png(path)["size"])})

    def comparison(self, state):
        evidence.comparison(self.folder, self.policy, state["patch"])

    def artifacts(self, state):
        approved = self.evidence(state)
        files = {label: (self.folder/(label+".png")).read_bytes() for label in ("before", "after")}
        require(all(dev.digest(raw) == approved[label]["sha256"] for label, raw in files.items()), "Image changed")
        return {label+".png": raw for label, raw in files.items()}

    def links(self):
        return [("Before", "before.png"), ("After", "after.png")]

    def section(self, url):
        return (self.caption + "\n\n| Before | After |\n| --- | --- |\n| ![Before](" + url + "/before.png?raw=true) | "
                "![After](" + url + "/after.png?raw=true) |")

    def result(self, count):
        return f"{count} focused Unity Editor tests passed."

    def brief(self, count):
        return f"{count} Editor tests passed."

    def verify(self, job, before):
        label = "before" if before else "after"
        data = job.checkout.baseline() if before else job.checkout.snapshot()
        source = dev.hashes(data)
        require(source == (job.scope_files if before else job.s["updated"]), "Unexpected source files")
        options = dict(source=source)
        script = dev.safe_path(self.folder.resolve(), label+".cs")
        require(dev.digest(script.read_bytes()) == job.info[label], "Untrusted preview script")
        job.ui.event("Checking Unity · " + label)
        require(editor(job, options, "script", "eval", "--code", IDLE, "--result-only").strip() == b"false",
                "Editor is busy, playing or has unsaved scenes")
        raw = editor(job, options, "script", "recompile", "--wait", "--format", "json")
        dev.atomic(self.folder/(label+"-compile.json"), raw)
        receipt = json.loads(raw)
        ground = None
        if receipt == {"status": "up_to_date"}:
            job.ui.event("Verifying current Editor compiler state · " + label)
            report = json.loads(editor(job, options, "console", "get", "--level", "error", "--format", "json"))
            ground = report.get("groundTruth") if isinstance(report, dict) else None
            dev.atomic(self.folder/(label+"-compiler-state.json"), json.dumps(ground).encode())
            if (not before and self.baseline_output and isinstance(ground,dict)
                    and same_test_output(self.baseline_output, report)):
                job.ui.event("No new errors since the passing baseline tests")
                ground = dict(ground, consoleErrors=0)
        status = compilation_status(receipt, ground)
        job.ui.event("Unity scripts " + status.replace("_", " ") + " · " + label)
        job.ui.event("Running focused Editor tests · " + label)
        test = evidence.test_file(self.folder, job.p, "baseline" if before else "tests")
        raw = editor(job, options, "test", "run", "--mode", "editor", "--filter", job.info["filter"],
                     "--format", "json")
        dev.atomic(test, raw)
        passed = evidence.passed(test, job.p["tests"])
        job.ui.event(str(passed["count"]) + " passed · " + label)
        if before and job.host.child is not None:
            report = json.loads(editor(job, options, "console", "get", "--level", "error", "--format", "json"))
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
        require(dev.digest(script.read_bytes()) == job.info[label], "Preview script changed")
        image = self.folder/(label+".png")
        require(not image.exists(), "Existing capture. Inspect the journal before retrying")
        measurement = editor(job, options, "script", "eval", "--file", str(script), "--result-only")
        dev.atomic(self.folder/(label+".txt"), measurement)
        require(dev.digest(script.read_bytes()) == job.info[label], "Preview script changed")
        if "design" in job.p:
            import design_handoff
            design_handoff.validate_pair(self.folder, job.p, label, measurement)
        else:
            require((job.info[label+"_text"] in measurement.decode("utf-8")) and
                    "lines=1 truncated=False" in measurement.decode("utf-8"), "Unexpected preview result")
        png = evidence.png(image)
        job.ui.images["/"+label] = image.read_bytes()
        job.ui.update(pictures=True, **{label:dict(size=png["size"], count=passed["count"])})
        job.ui.event(label.title() + " capture verified")

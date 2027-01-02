"""Station verification adapters. Never run a board-supplied command or a host Python module."""
import html
import json
import re
import subprocess
from uuid import uuid4

from board_connections import require
import development as dev


class UnityChecks:
    """Existing Editor verification supplies pinned reports and screenshots."""

    def __init__(self, folder, policy):
        self.folder, self.policy = folder, policy

    def baseline(self):
        p = self.policy
        return dict(before=dev.png(self.folder/"before.png"),
                    baseline_tests=dev.passed(dev.test_file(self.folder, p, "baseline"), p["tests"]))

    def applied(self, job, original, updated):
        # The Unity station manages its own Editor lifecycle after application.
        pass

    def evidence(self, state):
        result = dev.evidence(self.folder, self.policy)
        require(dev.test_file(self.folder, self.policy, "tests").stat().st_mtime_ns >= state["applied"] and
                (self.folder/"after.png").stat().st_mtime_ns >= state["applied"], "Stale evidence")
        return result

    def comparison(self, state):
        dev.comparison(self.folder, self.policy, state["patch"])


# Only the source of one approved module and case inputs reach the container.
# Expected values and the verdict stay on the host. Limit output before it crosses Docker.
HARNESS = """
import json, subprocess, sys
program = '''
import json, sys
source, function, inputs = json.load(sys.stdin)
module = {"__name__": "candidate"}
exec(compile(source, "candidate.py", "exec"), module)
print(json.dumps([module[function](*args) for args in inputs], allow_nan=False))
'''
p = subprocess.Popen([sys.executable, "-I", "-B", "-S", "-c", program],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
p.stdin.write(sys.stdin.buffer.read())
p.stdin.close()
result = p.stdout.read(65537)
if len(result) > 65536 or p.wait(timeout=5) != 0:
    sys.exit(1)
sys.stdout.buffer.write(result)
"""


def run_cases(image, source, function, inputs):
    name = "harmonics-check-" + uuid4().hex
    cmd = ["docker", "run", "--rm", "-i", "--pull=never", "--name", name, "--network=none",
           "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--log-driver=none",
           "--user=65534:65534", "--memory=128m", "--cpus=1", "--pids-limit=16", "--ulimit", "cpu=8:8",
           "--entrypoint", "python", image, "-I", "-B", "-S", "-c", HARNESS]
    try:
        proc = subprocess.run(cmd, input=json.dumps([source, function, inputs]).encode(),
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=15)
        raise
    require(proc.returncode == 0 and len(proc.stdout) <= 65536, "Isolated Python check failed")
    values = json.loads(proc.stdout)
    require(isinstance(values, list) and len(values) == len(inputs), "Incomplete case results")
    return values


class PythonCases:
    """Compare a single pure Python function with trusted input/output examples."""

    def __init__(self, folder, policy):
        self.folder = folder
        self.spec = policy["verification"]
        require(len(policy.get("files", [])) == 1, "Expected one Python file")
        self.file = policy["files"][0]
        cases = self.spec.get("cases")
        require(set(self.spec) == {"kind", "image", "function", "cases"}
                and isinstance(self.spec["image"], str) and isinstance(self.spec["function"], str)
                and re.fullmatch(r"sha256:[0-9a-f]{64}", self.spec["image"])
                and re.fullmatch(r"[A-Za-z_]\w{0,79}", self.spec["function"])
                and isinstance(cases, list) and 1 <= len(cases) <= 100
                and all(isinstance(c, dict) and set(c) == {"args", "expected"}
                        and isinstance(c["args"], list) for c in cases)
                and len(json.dumps(cases, allow_nan=False)) <= 32000, "Invalid Python verification profile")

    def baseline(self):
        return {"verification": dev.digest(self.spec)}

    def applied(self, job, original, updated):
        cases = self.spec["cases"]
        report = dict(patch=job.s["patch"], source=dev.hashes(updated), profile=dev.digest(self.spec))
        for label, data in (("before", original), ("after", updated)):
            job.allowed()
            require(job.checkout.snapshot() == updated, "Source changed during verification")
            report[label] = run_cases(self.spec["image"], dev.text(data[self.file]), self.spec["function"],
                                      [c["args"] for c in cases])
        job.allowed()
        require(job.checkout.snapshot() == updated, "Verified source changed")
        report["cases"] = cases
        passed = sum(dev.digest(value) == dev.digest(case["expected"])
                     for value, case in zip(report["after"], cases, strict=True))
        dev.atomic(self.folder/"cases.json", json.dumps(report, allow_nan=False).encode())
        require(passed == len(cases), "Python cases failed. Inspect cases.json")
        job.s["case_report"] = dev.digest(report)

    def evidence(self, state):
        report = json.loads(dev.safe_path(self.folder.resolve(), "cases.json", 2_000_000).read_bytes())
        require(state.get("case_report") == dev.digest(report) and report["patch"] == state["patch"]
                and report["source"] == state["updated"] and report["profile"] == dev.digest(self.spec),
                "Python evidence missing or changed")
        return dict(tests=dict(count=len(report["cases"]), sha256=state["case_report"]))

    def comparison(self, state):
        self.evidence(state)
        report = json.loads((self.folder/"cases.json").read_bytes())
        diff = (self.folder/"change.diff").read_text(encoding="utf-8")
        require(dev.digest(report) == state["case_report"] and dev.digest(diff) == state["patch"],
                "Report inputs changed")
        workers, rows = [], []
        for role, worker in zip(("Implementation", "Independent review"), state["reports"], strict=True):
            require(worker["result"] == "pass", "Missing worker receipt")
            details = " · ".join([worker["model"], worker["effort"], worker["basis"]])
            if worker.get("independence"):
                details += " · " + worker["independence"]
            workers.append(f'<section>{role}<h2>{html.escape(worker["actor"])}</h2>'
                           f'{html.escape(details)}<br>{html.escape(worker["finished"].replace("+00:00", "Z"))}</section>')
        correct = 0
        for case, before, after in zip(report["cases"], report["before"], report["after"], strict=True):
            correct += dev.digest(before) == dev.digest(case["expected"])
            cells = "".join("<td>" + html.escape(json.dumps(x, sort_keys=True)) + "</td>"
                            for x in (case["args"], before, after, case["expected"]))
            rows.append("<tr>" + cells + "</tr>")
        count = len(rows)
        page = f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Harmonics · Python verification</title>
<style>
*{{box-sizing:border-box}}body{{font:15px/1.55 system-ui;color:#1b263b;background:#f3f6fb;margin:0}}
main{{max-width:920px;margin:3rem auto;padding:0 20px}}header{{font-weight:700;color:#5636be}}
h1{{line-height:1.25;margin:.65em 0}}h2{{font-size:20px;color:#192347;margin:.25rem 0}}
article{{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px}}
section,pre,aside{{background:white;border:1px solid #dbe2ef;border-radius:12px;overflow:auto}}
section{{padding:16px 20px;color:#45526b;font-size:14px}}pre{{background:#182543;color:white;padding:18px}}
table{{width:100%;border-collapse:collapse;white-space:nowrap}}td,th{{padding:9px 16px;text-align:left}}
th{{color:#4b5571}}td{{font:14px monospace;border-top:1px solid #e7ebf3}}
td:nth-child(3),th:nth-child(3){{background:#e2f7ef;color:#116040}}small{{color:#566581}}
</style><main><header>Harmonics &nbsp; / &nbsp; Python verification</header>
<h1>{html.escape(self.spec["function"])} · {correct}/{count} → {count}/{count} cases passed</h1>
<article>{''.join(workers)}</article><pre>{html.escape(diff)}</pre>
<aside><table><tr><th>Arguments</th><th>Before</th><th>After</th><th>Expected</th></tr>
{''.join(rows)}</table></aside><p><small>Tested patch {state["patch"][:12]} · Independent review passed · Human verification pending</small></p></main></html>"""
        dev.atomic(self.folder/"comparison.html", page.encode())


def adapter(folder, policy):
    return {"unity": UnityChecks, "python-cases": PythonCases}[dev.project_kind(policy)](folder, policy)

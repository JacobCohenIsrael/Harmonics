"""Station verification adapters. Never run a board-supplied command or a host Python module."""
import base64
import codecs
import html
import io
import json
import re
import subprocess
import threading
import time
import tokenize
from uuid import uuid4

from board_connections import ReadError, require
import development as dev


class ProjectChecks:
    """Everything the station asks of a project type. The pipeline never names an engine, language or file type.

    A project type verifies an exact patch, supplies evidence a person can compare, and describes both in
    plain text. It cannot authorize anything, add a board or GitHub operation, or run a command from a job.
    """
    label = "Project"
    runtime = ""                    # Where verification runs, shown in the dashboard
    acceptance = None               # Default acceptance checks. None means the job must list them
    doubtful = ()                   # Words that make a tester's comment too uncertain for this project type
    evidence_dir = "docs/evidence/"  # Evidence is kept in the PR's commit history only
    launch = None                   # Button label when this station can open the project for a playtest
    intro = ""                      # Opening line of the draft
    outputs = ()                    # Verification files that a new base makes stale
    archived = ()                   # Files worth keeping with a renewal
    start = "verify the baseline"
    apply_request = ("Apply this patch?", "Apply and verify", "Review the entire diff below. This allows the station "
                     "to write those exact changes and repeat the configured verification. No commit or push.")
    play = "Check the acceptance criteria on this card."

    def __init__(self, folder, policy):
        self.folder, self.policy = folder, policy
        self.caption = policy.get("capture", self.label + " results before and after the change.")

    # Source scope
    @staticmethod
    def sources(policy):
        raise NotImplementedError

    @staticmethod
    def limit(policy, name):
        return 300000

    @staticmethod
    def dependencies(root, policy):
        """Check pinned inputs outside the editable files."""

    @staticmethod
    def background(root, policy):
        return set()

    # Verification
    def station(self, info):
        """Refuse an unsuitable station policy before any work starts."""

    def prepare(self, info, ui):
        """Load reference material before the first decision."""

    def host(self, root, notify, check):
        """The local process that verification uses, if any."""
        return NoHost()

    def idle(self, root):
        """Nothing else uses the checkout."""
        return True

    def baseline(self):
        raise NotImplementedError

    def verify(self, job, before):
        raise NotImplementedError

    def applied(self, job, original, updated):
        """Called after the approved patch is written."""

    def evidence(self, state):
        raise NotImplementedError

    def same_result(self, old, new):
        """Whether a repeated verification gives the reviewer the same inputs."""
        return old == new

    def unchanged(self, state):
        """Recheck stored inputs that are neither sources, patch nor evidence."""

    def renewable(self, info, state):
        """Check the saved inputs of an applied patch that has no verification results yet."""
        raise NotImplementedError

    # Implementation and review. A project type may narrow these, never widen them.
    def propose(self, job, edits):
        return edits()

    def install(self, job, edits):
        return edits()

    def proposed(self, state, data):
        updated, diff = dev.propose(data, self.policy["files"], state["proposal"])
        require(dev.digest(diff) == state["patch"] and dev.hashes(updated) == state["updated"], "Proposal changed")

    def independent(self, reviewer):
        """Refuse a reviewer that wrote other material this project type builds on, such as a design."""

    def review_task(self, job, source, diff, count):
        return dev.request(job.checkout.p, source, dict(diff=diff, tests=count))

    # What people see
    def show(self, ui):
        """Publish saved evidence to the dashboard."""

    def comparison(self, state):
        raise NotImplementedError

    def artifacts(self, state):
        """Name and exact bytes of each evidence file that the draft links to."""
        raise NotImplementedError

    def links(self):
        return [("Comparison", "comparison.md")]

    def section(self, url):
        return self.caption + "\n\n" + " · ".join(f"[{label}]({url}/{name})" for label, name in self.links())

    def result(self, count):
        return f"{count} checks passed."

    def brief(self, count):
        return self.result(count)


class NoHost:
    """Verification that leaves no process behind."""
    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def close(self):
        pass

    def playtest(self):
        raise ReadError("This project type has nothing to launch")


# Only one approved module's exact bytes and the case inputs reach the container. Expected values and the
# verdict stay on the host. The parent keeps its output closed to the candidate, whose own prints are dropped.
# The candidate still runs in the process that reports results, so cases catch mistakes, not hostile code.
HARNESS = """
import ctypes, json, os, subprocess, sys, threading
program = '''
import base64, json, os, sys
source, function, inputs = json.load(sys.stdin)
channel = int(sys.argv[1])
module = {"__name__": "candidate"}
exec(compile(base64.b64decode(source), "candidate.py", "exec"), module)
result = json.dumps([module[function](*args) for args in inputs], allow_nan=False).encode()
while result:
    result = result[os.write(channel, result):]
'''
if ctypes.CDLL(None).prctl(4, 0, 0, 0, 0) != 0:
    sys.exit(1)
watch = threading.Timer(20, os._exit, (1,))
watch.daemon = True
watch.start()
reader, writer = os.pipe()
p = subprocess.Popen([sys.executable, "-I", "-B", "-S", "-c", program, str(writer)], pass_fds=(writer,), env={},
                     stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
os.close(writer)
p.stdin.write(sys.stdin.buffer.read())
p.stdin.close()
with os.fdopen(reader, "rb") as channel:
    result = channel.read(65537)
if not result or len(result) > 65536 or p.wait() != 0:
    sys.exit(1)
sys.stdout.buffer.write(result)
"""
LIMIT = 65536
# Docker copies proxy settings, which can hold credentials, from its client configuration.
PROXIES = [name for key in ("HTTP", "HTTPS", "FTP", "ALL", "NO") for name in (key+"_PROXY", key.lower()+"_proxy")]


def module_source(raw):
    """The container must read the file as Python does, without decoding that hides code from a reviewer."""
    try:
        encoding = codecs.lookup(tokenize.detect_encoding(io.BytesIO(raw).readline)[0]).name
    except SyntaxError:
        encoding = None
    require(encoding in ("utf-8", "utf-8-sig"), "Python files must be UTF-8 without another coding declaration")
    return base64.b64encode(raw).decode()


def local_docker():
    host = subprocess.run(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
    require(host.returncode == 0 and host.stdout.decode().strip().startswith(("unix://", "npipe:////./")),
            "Python checks need a local Docker daemon")


def remove(name):
    for _ in range(5):
        subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        left = subprocess.run(["docker", "ps", "-aq", "--filter", "name=^/"+name+"$"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
        if left.returncode == 0 and not left.stdout.strip():
            return
        time.sleep(.5)
    raise ReadError("Could not remove the check container " + name + ". Remove it before continuing")


def bounded(cmd, data, timeout):
    """Read at most the limit while the process runs. Overflow and timeouts kill it."""
    output, done = bytearray(), threading.Event()
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        def send():
            try:
                with proc.stdin:
                    proc.stdin.write(data)
            except OSError:
                pass  # The exit status decides.

        def receive():
            while len(output) <= LIMIT and (chunk := proc.stdout.read1(8192)):
                output.extend(chunk)
            done.set()
        workers = [threading.Thread(target=f, daemon=True) for f in (send, receive)]
        try:
            for worker in workers:
                worker.start()
            end = time.monotonic() + timeout
            require(done.wait(timeout), "Isolated Python check timed out")
            require(len(output) <= LIMIT, "Isolated Python check returned too much output")
            try:
                status = proc.wait(max(0.1, end-time.monotonic()))
            except subprocess.TimeoutExpired:
                raise ReadError("Isolated Python check timed out") from None
        finally:
            proc.kill()
            for worker in workers:
                worker.join(5)
    require(status == 0, "Isolated Python check failed")
    return bytes(output)


def run_cases(image, source, function, inputs):
    payload = json.dumps([module_source(source), function, inputs]).encode()
    local_docker()
    name = "harmonics-check-" + uuid4().hex
    cmd = ["docker", "run", "--rm", "-i", "--pull=never", "--name", name, "--network=none",
           "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--log-driver=none",
           "--user=65534:65534", "--memory=128m", "--cpus=1", "--pids-limit=16", "--ulimit", "cpu=8:8",
           *("--env=" + key + "=" for key in PROXIES),
           "--entrypoint", "python", image, "-I", "-B", "-S", "-c", HARNESS]
    try:
        raw = bounded(cmd, payload, 30)
    finally:
        remove(name)
    values = json.loads(raw)
    require(isinstance(values, list) and len(values) == len(inputs), "Incomplete case results")
    return values


class PythonCases(ProjectChecks):
    """Compare a single pure Python function with trusted input/output examples."""
    label = "Python"
    runtime = "Python · isolated container without network"
    outputs = ("cases.json",)
    start = "run the cases on the current code"
    apply_request = ("Apply this patch?", "Apply and verify", "Review the entire diff below. This allows the station "
                     "to write those exact changes and run the configured cases on both versions in isolated "
                     "containers. No commit or push.")

    def __init__(self, folder, policy):
        super().__init__(folder, policy)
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

    @staticmethod
    def sources(policy):
        require(len(policy["files"]) == 1 and policy["files"][0].endswith(".py")
                and all(n.endswith((".md", ".py")) for n in policy["context"]), "Invalid Python source scope")

    def baseline(self):
        return {"verification": dev.digest(self.spec)}

    def verify(self, job, before):
        data = job.checkout.baseline() if before else job.checkout.snapshot()
        if before:
            job.ui.event("Running the cases on the current code")
            values = run_cases(self.spec["image"], data[self.file], self.spec["function"],
                               [c["args"] for c in self.spec["cases"]])
            correct = sum(dev.digest(v) == dev.digest(c["expected"])
                          for v, c in zip(values, self.spec["cases"], strict=True))
            job.ui.event(f"{correct} of {len(values)} cases pass before the change")
            return
        if not (self.folder/"cases.json").exists():
            # A new base made the earlier report stale. Compare again with the committed version.
            job.ui.event("Repeating the cases on both versions")
            original = dict(data)
            original[self.file] = subprocess.run(
                ["git", "-C", str(job.checkout.root), "cat-file", "blob", "HEAD:"+self.file],
                check=True, timeout=45, stdout=subprocess.PIPE).stdout
            self.applied(job, original, data)
        self.evidence(job.s)
        self.show(job.ui)
        job.ui.event(f"{len(self.spec['cases'])} cases passed · before and after recorded")

    def applied(self, job, original, updated):
        cases = self.spec["cases"]
        report = dict(patch=job.s["patch"], source=dev.hashes(updated), profile=dev.digest(self.spec))
        for label, data in (("before", original), ("after", updated)):
            job.allowed()
            require(job.checkout.snapshot() == updated, "Source changed during verification")
            report[label] = run_cases(self.spec["image"], data[self.file], self.spec["function"],
                                      [c["args"] for c in cases])
        job.allowed()
        require(job.checkout.snapshot() == updated, "Verified source changed")
        report["cases"] = cases
        passed = sum(dev.digest(value) == dev.digest(case["expected"])
                     for value, case in zip(report["after"], cases, strict=True))
        dev.atomic(self.folder/"cases.json", json.dumps(report, allow_nan=False).encode())
        require(passed == len(cases), "Python cases failed. Inspect cases.json")
        job.s["case_report"] = dev.digest(report)

    def validated(self, state):
        """Read the report once. Everything derived from it uses these exact contents."""
        report = json.loads(dev.safe_path(self.folder.resolve(), "cases.json", 2_000_000).read_bytes())
        require(state.get("case_report") == dev.digest(report) and report["patch"] == state["patch"]
                and report["source"] == state["updated"] and report["profile"] == dev.digest(self.spec),
                "Python evidence missing or changed")
        return report

    def evidence(self, state):
        report = self.validated(state)
        return dict(tests=dict(count=len(report["cases"]), sha256=state["case_report"]))

    def renewable(self, info, state):
        self.evidence(state)

    @staticmethod
    def rows(report):
        return list(zip(report["cases"], report["before"], report["after"], strict=True))

    def show(self, ui):
        if (self.folder/"cases.json").exists():
            # A failed run keeps its report. Show what happened, not what was hoped for.
            rows = self.rows(json.loads((self.folder/"cases.json").read_bytes()))
            correct = [dev.digest(b) == dev.digest(c["expected"]) for c, _, b in rows]
            lines = [f"{json.dumps(c['args'])}  before {json.dumps(a)}  after {json.dumps(b)}" +
                     ("" if ok else f"  FAILED, expected {json.dumps(c['expected'])}")
                     for (c, a, b), ok in zip(rows, correct, strict=True)]
            ui.update(after=dict(count=len(rows), passed=sum(correct)), comparison="\n".join(lines))

    def artifacts(self, state):
        rows = self.rows(self.validated(state))

        def cell(value):
            text = html.escape(json.dumps(value, sort_keys=True))
            return "<code>" + re.sub(r"([|`*_\[\]\\~])", lambda m: f"&#{ord(m[0])};", text) + "</code>"

        lines = [f"# {self.spec['function']}", "", f"Patch {state['patch'][:12]}", "",
                 "| Arguments | Before | After | Expected |", "| --- | --- | --- | --- |"]
        lines += ["| " + " | ".join(map(cell, (c["args"], a, b, c["expected"]))) + " |" for c, a, b in rows]
        return {"comparison.md": ("\n".join(lines) + "\n").encode()}

    def result(self, count):
        return f"{count} isolated Python cases passed."

    def comparison(self, state):
        report = self.validated(state)
        diff = (self.folder/"change.diff").read_text(encoding="utf-8")
        require(dev.digest(diff) == state["patch"],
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


def kind(policy):
    """Find the project type. Optional integrations load only for the jobs that use them."""
    name = dev.project_kind(policy)
    if name == "unity":
        from unity_checks import UnityChecks
        return UnityChecks
    return {"python-cases": PythonCases}[name]


def adapter(folder, policy):
    return kind(policy)(folder, policy)

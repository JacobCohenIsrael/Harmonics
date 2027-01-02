"""Local, shift-owned Unity Editor. Never adopt a process found through discovery."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from board_connections import ReadError, require

PROBE = ("return new { batch=UnityEngine.Application.isBatchMode, "
         "gpu=UnityEngine.SystemInfo.graphicsDeviceType.ToString(), "
         "pid=System.Diagnostics.Process.GetCurrentProcess().Id };")
BUSY = ("return UnityEditor.EditorApplication.isPlayingOrWillChangePlaymode || "
        "UnityEditor.EditorApplication.isCompiling || UnityEditor.EditorApplication.isUpdating || "
        "UnityEditor.SceneManagement.PrefabStageUtility.GetCurrentPrefabStage()!=null || "
        "System.Linq.Enumerable.Any(System.Linq.Enumerable.Range(0,UnityEngine.SceneManagement.SceneManager.sceneCount),"
        " i=>UnityEngine.SceneManagement.SceneManager.GetSceneAt(i).isDirty);")


def installation(root):
    text = (root/"ProjectSettings"/"ProjectVersion.txt").read_text(encoding="utf-8-sig")
    match = re.search(r"^m_EditorVersion: ([0-9]+\.[0-9]+\.[0-9]+[abfp][0-9]+)$", text, re.M)
    require(match, "Missing or unsupported project Editor version")
    version = match[1]
    if os.environ.get("HARMONICS_UNITY_EDITOR"):
        path = Path(os.environ["HARMONICS_UNITY_EDITOR"])
    elif sys.platform == "win32":
        path = Path(os.environ["ProgramFiles"])/"Unity"/"Hub"/"Editor"/version/"Editor"/"Unity.exe"
    elif sys.platform == "darwin":
        path = Path("/Applications/Unity/Hub/Editor")/version/"Unity.app/Contents/MacOS/Unity"
    else:
        path = Path.home()/"Unity/Hub/Editor"/version/"Editor/Unity"
    require(path.is_absolute() and path.is_file() and path.name in ("Unity", "Unity.exe"),
            f"Install Unity {version} or set HARMONICS_UNITY_EDITOR on this station")
    return path.resolve(strict=True), version


class UnityHost:
    """Keep the Popen handle, project, actual port and PID together until verification ends."""
    def __init__(self, root, folder, notify=print, check=lambda: None):
        self.root = Path(root).resolve(strict=True)
        self.folder = Path(folder).resolve(strict=True)
        self.notify, self.check = notify, check
        self.child = self.port = self.gpu = None
        self.cli = shutil.which("unity")
        self.started = time.monotonic()
        self.attempt = 0
        self.phase = "preflight"

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def record(self, event, **fields):
        # Keep structured metadata only. Never log paths, command text, or raw CLI streams.
        row = dict(utc=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                   elapsed_ms=int((time.monotonic()-self.started)*1000), phase=self.phase,
                   attempt=self.attempt, pid=self.child.pid if self.child else None,
                   event=event, **fields)
        with (self.folder/"unity-handshake.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(row)+"\n")

    def pending(self, reason, **fields):
        owned = self.child is not None and self.child.poll() is None
        self.record("retry" if owned else "refused", reason=reason, **fields)
        require(owned, "Unity discovery inconclusive. See unity-handshake.jsonl")
        return []

    def status(self):
        require(self.cli and Path(self.cli).suffix.lower() not in (".cmd",".bat"), "Native Unity CLI required")
        self.attempt += 1
        try:
            result = subprocess.run([self.cli, "status", "--project-path", str(self.root), "--format", "json"],
                                    cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        except subprocess.TimeoutExpired:
            return self.pending("status timeout")
        meta = dict(exit=result.returncode, stderr_bytes=len(result.stderr or b""))
        try:
            doc = json.loads(result.stdout)
        except (ValueError, UnicodeError):
            return self.pending("invalid JSON", **meta)
        data = doc.get("data") if isinstance(doc, dict) else None
        items = data.get("instances") if isinstance(data, dict) else None
        errors = doc.get("errors", []) if isinstance(doc, dict) else None
        codes = [e.get("code") if isinstance(e, dict) else None for e in errors] if isinstance(errors, list) else [None]
        meta["codes"] = [c if isinstance(c, str) and re.fullmatch("[A-Z0-9_]{1,80}", c) else "UNKNOWN"
                         for c in codes[:8]]
        if not isinstance(items, list) or any(not isinstance(i, dict) for i in items):
            return self.pending("missing instances", **meta)
        meta.update(partial=data.get("partial", False), count=len(items))
        self.record("status", **meta, instances=[{k:i.get(k) for k in ("pid","port","state","role","batchmode","editorVersion")}
                                                for i in items[:4]])
        require(len(items) <= 1, "Ambiguous Unity target")
        if items and self.child is not None:
            i = items[0]
            # A partial response cannot authorize a command. Reject known conflicts even during startup.
            if i.get("pid") is not None:
                require(i["pid"] == self.child.pid, "Different Unity PID during discovery")
            if i.get("projectPath"):
                require(Path(i["projectPath"]).resolve() == self.root, "Different Unity project during discovery")
            if all(i.get(k) is not None for k in ("pid","projectPath","editorVersion","role","batchmode","port")):
                self.own(i)
            else:
                return self.pending("incomplete identity", **meta)
        complete = (meta["partial"] is False and data.get("nextPage") is None
                    and data.get("total", len(items)) == len(items))
        if complete and not items and result.returncode == 12 and codes == ["STATUS_NO_INSTANCES"]:
            return []
        if not complete or result.returncode or doc.get("success") is not True or codes:
            return self.pending("discovery not complete", **meta)
        return items

    def own(self, instance):
        require(self.child is not None and self.child.poll() is None and instance.get("pid") == self.child.pid
                and instance.get("projectPath") and Path(instance["projectPath"]).resolve() == self.root
                and instance.get("editorVersion") == self.version and instance.get("role") == "main"
                and instance.get("batchmode") is True and type(instance.get("port")) is int
                and 0 < instance["port"] < 65536 and self.port in (None, instance["port"]),
                "Different Unity instance. Refusing to attach or close it")

    def available(self):
        self.phase = "preflight"
        require(not self.status() and not (self.root/"Temp"/"UnityLockfile").exists(),
                "This worktree is already open or locked. Close it before starting a worker")

    def invoke(self, *args, timeout=30):
        require(self.child is not None and self.child.poll() is None, "Worker Editor exited")
        return subprocess.run([self.cli,"command","--project-path",str(self.root),"--pid",str(self.child.pid),
                               "--caller","plugin","--skill","unity-pipeline",*args], cwd=self.root,
                              check=True, stdout=subprocess.PIPE, timeout=timeout).stdout

    def ensure(self):
        self.check()
        if self.child is not None and self.child.poll() is not None:
            self.notify("Worker Editor exited · starting a fresh batch process")
            self.child = self.gpu = self.port = None
        if self.child is None:
            exe, self.version = installation(self.root)
            self.available()
            self.check()
            log = self.folder/f"unity-batch-{time.time_ns()}.log"
            self.notify(f"Starting Unity {self.version} · batch mode with graphics")
            self.child = subprocess.Popen([str(exe),"-batchmode","-projectPath",str(self.root),"-logFile",str(log)],
                                          cwd=self.root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL,
                                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            self.notify(f"Waiting for Pipeline · PID {self.child.pid} · {log.name}")
        self.phase = "startup" if self.port is None else "reuse"
        until = time.monotonic() + (240 if self.port is None else 60)
        while time.monotonic() < until:
            self.check()
            require(self.child.poll() is None, "Worker Editor exited. Inspect its batch log")
            items = self.status()
            if items:
                require(len(items) == 1, "Ambiguous Unity target")
                self.own(items[0])
                if items[0].get("state") == "ready":
                    self.port = items[0]["port"]
                    if self.gpu is None:
                        self.check()
                        try:
                            probe = json.loads(self.invoke("script","eval","--code",PROBE,"--result-only"))
                        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as error:
                            self.record("probe retry", reason=type(error).__name__, exit=getattr(error, "returncode", None))
                            time.sleep(1)
                            continue
                        self.check()
                        require(isinstance(probe, dict) and isinstance(probe.get("gpu"), str), "Invalid GPU probe")
                        require(probe["pid"] == self.child.pid and probe["batch"] is True
                                and probe["gpu"] not in ("Null", "None", "", None), "Batch GPU unavailable")
                        self.gpu = probe["gpu"]
                        self.record("ready", gpu=self.gpu, port=self.port)
                        self.notify(f"Headless Unity · {self.gpu} · PID {self.child.pid} · port {self.port}")
                    return self.child.pid, self.port
            time.sleep(1)
        self.record("timeout")
        raise ReadError("Unity did not become ready. See unity-handshake.jsonl")

    def command(self, *args, timeout=180, verify=lambda: None):
        self.ensure()
        self.check()
        verify()
        return self.invoke(*args, timeout=timeout)

    def close(self):
        child = self.child
        if child is None:
            return
        self.phase = "shutdown"
        if child.poll() is None:
            # Cleanup also runs on expiry. Never kill a PID or save/discard dirty state.
            until = time.monotonic()+45
            while child.poll() is None:
                items = self.status()
                if items:
                    require(len(items)==1, "Cannot safely identify the worker Editor to close")
                    self.own(items[0])
                    if items[0].get("state") == "ready":
                        ready = self.invoke("script","eval","--code",BUSY,"--result-only").strip()
                        require(ready == b"false", "Editor busy or dirty. Left running for inspection")
                        self.invoke("editor","quit","--format","json")
                        child.wait(timeout=60)
                        break
                require(time.monotonic()<until, "Could not confirm shutdown. Inspect worker PID locally")
                time.sleep(1)
        self.record("stopped", exit=child.poll())
        self.notify(f"Worker Unity stopped · PID {child.pid}")
        self.child = self.gpu = self.port = None

    def playtest(self):
        """Only the authenticated playtest action can reach this path. Ownership passes to the human."""
        self.check()
        require(self.child is None, "Worker Editor is still attached")
        exe, _ = installation(self.root)
        self.available()
        self.check()
        human = subprocess.Popen([str(exe),"-projectPath",str(self.root)],cwd=self.root,
                                 stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        self.notify(f"Human playtest launch requested · PID {human.pid}")
        return human.pid

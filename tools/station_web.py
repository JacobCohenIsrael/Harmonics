"""Loopback dashboard. Read-only shell until the owner supplies the launcher capability."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import secrets
import threading
import time

from board_connections import ReadError, require
from stage_flow import utc

ASSETS = Path(__file__).parent / "station_ui"


class Panel:
    def __init__(self, info):
        self.cv = threading.Condition()
        self.data = dict(info, events=[], mode="starting", gate=None, results=[], step=0)
        self.images = {}
        self.answer = None
        self.stop = threading.Event()
        self.revoked = threading.Event()
        self.deadline = None

    def update(self, **fields):
        with self.cv:
            self.data.update(fields)

    def event(self, message, step=None, **fields):
        with self.cv:
            if step is not None:
                self.data["step"] = step
            self.data.update(fields)
            self.data["events"].append(dict(at=utc(), text=message))
            self.data["message"] = message

    def snapshot(self):
        with self.cv:
            return json.dumps(self.data, ensure_ascii=False).encode()

    def check(self):
        require(not self.revoked.is_set(), "Stopped by operator")
        require(not self.stop.is_set(), "Station shutting down")
        require(self.deadline is None or time.time() < self.deadline, "Shift expired")

    def ask(self, title, action, detail, binding, kind="normal", *, refresh=None):
        with self.cv:
            self.check()
            self.answer = None
            self.data.update(mode="waiting", gate=dict(title=title, action=action, detail=detail,
                             nonce=secrets.token_hex(24), binding=binding, kind=kind))
            if self.data.get("message") != title:
                self.event(title)
            until = time.monotonic()+refresh if refresh else None
            while self.answer is None:
                self.check()
                if until and time.monotonic() >= until:
                    self.data.update(gate=None,mode="working",can_playtest=False)
                    return None
                self.cv.wait(0.5)
            self.check()
            return self.answer

    def decide(self, req):
        with self.cv:
            require(isinstance(req, dict) and self.data["mode"] in ("working", "waiting"), "Inactive")
            # An in-flight Stop can still revoke an active shift as the server shuts down.
            if req == {"stop": True}:
                self.revoked.set()
                self.stop.set()
                self.data.update(mode="stopping", gate=None)
                self.cv.notify_all()
                return
            self.check()
            gate = self.data["gate"]
            require(gate and self.data["mode"] == "waiting" and self.answer is None and
                    req.get("nonce") == gate["nonce"] and req.get("binding") == gate["binding"],
                    "Stale request")
            fields = {"nonce", "binding"}
            if req.get("open_playtest") is True:
                require(gate["kind"] in ("draft","play","feedback") and self.data.get("can_playtest") is True
                        and set(req) == fields | {"open_playtest"}, "Playtest launch unavailable")
                self.answer = req
                self.data.update(mode="working", gate=None, can_playtest=False)
                self.event("Human opened the project for playtesting")
                self.cv.notify_all()
                return
            require(gate["kind"] != "feedback", "Waiting for the designated tester")
            if gate["kind"] == "design":
                fields.add("choice")
                require(req.get("choice") in ("A", "B", "C", "none"), "Select a displayed treatment")
            if gate["kind"] == "play":
                fields.add("checks")
                results, ids = req.get("checks"), [c["id"] for c in self.data.get("acceptance", [])]
                require(ids and isinstance(results, dict) and set(results) == set(ids) and
                        all(results[k] in ("passed", "waived") for k in ids),
                        "Every check needs an explicit verdict")
            require(set(req) == fields, "Unexpected input")
            self.answer = req
            self.data.update(mode="working", gate=None)
            self.event("Checking design choice" if gate["kind"] == "design" else "Approved · " + gate["action"])
            self.cv.notify_all()


class Dashboard(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, port, panel):
        super().__init__(("127.0.0.1", port), Handler)
        self.panel = panel
        self.token = secrets.token_urlsafe(32)
        self.authority = "127.0.0.1:" + str(self.server_port)
        self.origin = "http://" + self.authority

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(5)
        return conn, addr


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, data=b"", mime="text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src blob:; base-uri 'none'; "
                         "frame-ancestors 'none'; form-action 'none'; object-src 'none'")
        self.end_headers()
        self.wfile.write(data)

    def refuse(self, code):
        """Read a small body first. Closing with unread input resets the connection, which can lose the answer."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if 0 < length <= 65536 and not self.headers.get("Transfer-Encoding"):
                self.rfile.read(length)
        except (OSError, ValueError):
            pass  # Slow or malformed. The answer no longer matters.
        self.close_connection = True
        self.send(code)

    def trusted(self):
        return (self.headers.get_all("Host") == [self.server.authority] and
                secrets.compare_digest(self.headers.get("Authorization", "").encode(),
                                       ("Bearer " + self.server.token).encode()))

    def do_GET(self):
        if self.headers.get_all("Host") != [self.server.authority]:
            return self.send(403)
        static = {"/": ("index.html", "text/html; charset=utf-8"),
                  "/app.js": ("app.js", "text/javascript; charset=utf-8"), "/app.css": ("app.css", "text/css")}
        if self.path in static:
            name, mime = static[self.path]
            if self.server.panel.data.get("workflow") == "design":
                name = "design/" + name
            return self.send(200, (ASSETS/name).read_bytes(), mime)
        if not self.trusted():
            return self.send(403)
        if self.path == "/state":
            return self.send(200, self.server.panel.snapshot(), "application/json")
        if self.path in self.server.panel.images:
            return self.send(200, self.server.panel.images[self.path], "image/png")
        self.send(404)

    def do_POST(self):
        if (self.path != "/decision" or not self.trusted() or self.headers.get_all("Origin") != [self.server.origin]
                or self.headers.get("Content-Type") != "application/json" or self.headers.get("Transfer-Encoding")):
            return self.refuse(403)
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= 2048:
                return self.refuse(409)
            self.server.panel.decide(json.loads(self.rfile.read(n)))
        except (TypeError, ValueError, ReadError):
            return self.send(409)
        self.send(204)

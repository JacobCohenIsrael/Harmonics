"""A synthetic second provider for offline tests. Its IDs, links and moves work nothing like Trello's.

Tickets are named like PLAN-7, stages are numeric statuses, and a move is a named transition that only
some stages offer. It keeps everything in memory and has no live counterpart.
"""
from datetime import datetime, timedelta, timezone
import re

from board_connections import TemporaryReadError, require
from ticket_board import OPERATIONS, Board

NAMES = ("Backlog", "Ready", "Develop", "Review", "Test", "Ready to Merge", "Done")
MEMBER = "person:17"
LINK = "https://tickets.example.org/browse/PLAN-7"


def status(name):
    return str(10001 + NAMES.index(name))


class Service:
    """The remote side: one ticket, its comments and its permitted transitions."""

    def __init__(self, title="Title", description="Details", stage="Ready"):
        self.ticket = dict(key="PLAN-7", summary=title, body=description, status=status(stage), archived=False)
        self.comments, self.changes, self.sent, self.delivered = [], [], [], []
        self.transitions = {a: [dict(id="go-" + b.lower().replace(" ", "-"), to=status(b))]
                            for a, b in zip(map(status, NAMES), NAMES[1:])}
        self.lose = set()  # Writes that succeed although their response never arrives.
        self.after = lambda name: None
        self.clock = datetime.now(timezone.utc)

    def now(self):
        self.clock = max(datetime.now(timezone.utc), self.clock + timedelta(milliseconds=1))
        return self.clock.isoformat()

    def write(self, kind, value):
        self.sent.append((kind, value))
        if kind == "transition":
            choice = next(t for t in self.transitions[self.ticket["status"]] if t["id"] == value)
            before, self.ticket["status"] = self.ticket["status"], choice["to"]
            self.changes.append(dict(id=f"change-{len(self.changes)}", at=self.now(), was=before, now=choice["to"]))
            self.after(NAMES[int(choice["to"]) - 10001])
        else:
            self.say(MEMBER, value)
        if kind in self.lose:
            raise TemporaryReadError("Response lost")

    def say(self, who, text):
        self.comments.append(dict(ref=f"note-{len(self.comments)}", at=self.now(), who=who, text=text))


class TransitionBoard(Board):
    label = "Ticketing"
    operations = {"token": frozenset(OPERATIONS), "reader": frozenset(["snapshot", "ticket", "member"])}

    def __init__(self, service, connection="token"):
        self.service = service
        super().__init__(dict(site="tickets.example.org", plan="PLAN"), connection)

    def check_scope(self, scope):
        require(set(scope) == {"site", "plan"}, "Expected a site and a plan")

    def check_id(self, value):
        require(re.fullmatch(self.scope["plan"] + r"-\d+|\d{5}", value), "Invalid ticket or status")

    def check_member(self, value):
        require(isinstance(value, str) and re.fullmatch(r"person:\d+", value), "Unknown person")

    def identifier(self, url):
        match = re.fullmatch(r"https://tickets\.example\.org/browse/(PLAN-\d+)", url)
        require(match, "Expected a ticket link")
        return match[1]

    def snapshot(self):
        t = self.service.ticket
        return dict(id="PLAN", name="Plan", stages=[dict(id=status(n), name=n) for n in NAMES],
                    tickets=[dict(id=t["key"], identifier=t["key"], title=t["summary"], stage=t["status"])])

    def ticket(self, ticket):
        t = self.service.ticket
        require(t["key"] == ticket, "Unknown ticket")
        return dict(id=ticket, stage=t["status"], title=t["summary"], description=t["body"], url=LINK,
                    closed=t["archived"], complete=t["status"] == status("Done"), more_comments=False,
                    comments=[dict(id=c["ref"], date=c["at"], text=c["text"], author=dict(id=c["who"]))
                              for c in reversed(self.service.comments)])

    def last_move(self, ticket):
        changes = self.service.changes
        return dict(id=changes[-1]["id"], date=changes[-1]["at"], source=changes[-1]["was"],
                    target=changes[-1]["now"]) if changes else None

    def member(self):
        return MEMBER

    def move(self, ticket, stage, check):
        offered = self.service.transitions.get(self.service.ticket["status"], [])
        leading = [t["id"] for t in offered if t["to"] == stage]
        require(len(leading) == 1, "No single permitted transition to this stage")
        check()
        self.service.write("transition", leading[0])

    def comment(self, ticket, text, check):
        check()
        self.service.write("comment", text)

    def watched(self):
        return True

    def deliver(self, snapshot, sample=None):
        self.service.delivered.append((snapshot, sample))

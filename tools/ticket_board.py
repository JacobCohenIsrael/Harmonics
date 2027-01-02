"""The board contract. Jobs, stations and monitors use these operations and never a provider's own API.

Ticket, stage, board, member and comment IDs are opaque strings. Only the provider checks or interprets them.
"""
from board_connections import require

OPERATIONS = dict(snapshot="read the board", ticket="read a ticket with its comments",
                  history="read stage history", member="identify the current member",
                  move="move a ticket", comment="add a comment")

# Private files and receipts saved before this contract keep their field names and digests.
EARLIER = dict(ticket="card", stages="lists", ticket_url="card_url", stage_id="list_id", tester="tester_ari")


def field(record, name, *default):
    """Read a job field by its contract name or the name used by earlier files, never both."""
    earlier = EARLIER[name]
    require(not (name in record and earlier in record), "Use either " + name + " or " + earlier + ", not both")
    if default and name not in record:
        return record.get(earlier, *default)
    return record[name if name in record else earlier]


def stage_key(policy):
    """Acceptance receipts are compared exactly, so each job keeps the field name it started with."""
    return "list_id" if "card" in policy else "stage_id"


class Board:
    """One board, read and written through one named connection. There is no fallback to another."""
    label = ""            # Name shown to people
    operations = {}       # Connection name to the operations it supports

    def __init__(self, scope, connection):
        require(connection in self.operations, "Unsupported " + self.label + " connection")
        self.check_scope(scope)
        self.scope, self.connection = scope, connection

    def needs(self, *operations):
        """Refuse a job before it starts when this connection cannot finish it."""
        missing = [OPERATIONS[o] for o in operations if o not in self.operations[self.connection]]
        require(not missing, f"The {self.label} connection {self.connection!r} cannot " + " or ".join(missing))

    def bind(self, policy):
        """Return the ticket and the stages of a job that belongs to this board."""
        require(self.scope_of(policy) == self.scope, "Wrong project or connection")
        ticket, stages = field(policy, "ticket"), field(policy, "stages")
        for value in (ticket, *stages.values()):
            self.check_id(value)
        require(len(set(stages.values())) == len(stages), "Ambiguous stage IDs")
        return ticket, stages

    def scope_of(self, policy):
        return policy.get("scope")

    # Validation. Each raises ReadError.
    def check_scope(self, scope):
        raise NotImplementedError

    def check_id(self, value):
        """A ticket or stage ID as written in a private job."""
        raise NotImplementedError

    def check_member(self, value):
        raise NotImplementedError

    def identifier(self, url):
        """The short, human-readable ticket name in a valid ticket link."""
        raise NotImplementedError

    # Operations. Reads may raise TemporaryReadError, which is safe to retry on the same connection.
    def snapshot(self):
        """dict(id, name, stages=[dict(id, name)], tickets=[dict(id, identifier, title, stage)])"""
        raise NotImplementedError

    def ticket(self, ticket):
        """dict(id, stage, title, description, url, closed, complete, comments, more_comments)

        Comments are dict(id, date, text, author=dict(id)). Dates are ISO 8601 with a time zone.
        """
        raise NotImplementedError

    def last_move(self, ticket):
        """dict(id, date, source, target) of the latest stage change, or None when none is recorded yet."""
        raise NotImplementedError

    def member(self):
        """The ID of the member this connection acts as."""
        raise NotImplementedError

    def move(self, ticket, stage, check):
        """Request one move to a stage. The caller reads the board back to confirm it.

        The provider decides how: a list change, or the one permitted transition that leads there.
        Call check() immediately before the write and never send the write twice.
        """
        raise NotImplementedError

    def comment(self, ticket, text, check):
        """Request one comment, with the same single-write rule as move()."""
        raise NotImplementedError

    # The coordinator that shows this board.
    def watched(self):
        """True when the running coordinator is limited to this board."""
        raise NotImplementedError

    def deliver(self, snapshot, sample=None):
        """Send the coordinator a board snapshot with an optional workflow sample."""
        raise NotImplementedError

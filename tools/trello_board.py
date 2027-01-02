"""Trello as a ticket board: links, IDs, tool names and its interchangeable connections."""
import re

from board_connections import ReadError, codex_apps, require
from ticket_board import OPERATIONS, Board
import trello_read as reader

# Fixed allowlist. Neither board content nor private files can name a tool or an action.
TOOLS = dict(ticket=("trelloReadCard", "get"), history=("trelloReadBoard", "list_activity"),
             member=("trelloReadMember", "get_me"), move=("trelloWriteCard", "move"),
             comment=("trelloWriteCard", "add_comment"))


def codex(tool, action):
    return codex_apps("trello." + tool, action)


CHANNELS = {"mcp": codex}


def hex_id(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{24}", value)


class TrelloBoard(Board):
    label = "Trello"
    operations = {"mcp": frozenset(OPERATIONS), "rest": frozenset(["snapshot"])}
    overlay, script = "compose.trello.yaml", "trello_read.py"
    docker_env = staticmethod(reader.docker_env)

    def check_scope(self, scope):
        require(set(scope) == {"board_id", "workspace_id"} and all(map(hex_id, scope.values())),
                "Expected full Trello board and workspace IDs")

    def settings(self):
        return {"HARMONICS_TRELLO_BOARD_ID": self.scope["board_id"],
                "HARMONICS_TRELLO_WORKSPACE_ID": self.scope["workspace_id"],
                "HARMONICS_TRELLO_CONNECTION": self.connection}

    def scope_of(self, policy):
        if "board" in policy:
            require("scope" not in policy, "Use either scope or board and workspace, not both")
            return dict(board_id=policy["board"], workspace_id=policy["workspace"])
        return super().scope_of(policy)

    def check_id(self, value):
        require(hex_id(value), "Expected full Trello card and list IDs")

    def check_member(self, value):
        require(isinstance(value, str) and re.fullmatch("ari:cloud:trello::user/[a-f0-9]{24}", value),
                "Unknown Trello account")

    def identifier(self, url):
        match = re.fullmatch(r"https://trello\.com/c/([A-Za-z0-9]+)", url)
        require(match, "Expected a Trello card link")
        return match[1]

    @property
    def pair(self):
        return self.scope["board_id"], self.scope["workspace_id"]

    def channel(self, operation):
        self.needs(operation)
        return CHANNELS[self.connection](*TOOLS[operation])

    def ari(self, kind, value):
        return f"ari:cloud:trello::{kind}/workspace/{self.scope['workspace_id']}/{value}"

    def local(self, kind, value):
        workspace, found = reader.trello_id(value, kind)
        require(workspace == self.scope["workspace_id"], "Different Trello workspace")
        return found

    def snapshot(self):
        require(self.watched(), "Coordinator scope changed")
        found = reader.fetch(reader.CONNECTIONS[self.connection], *self.pair)
        return dict(id=found["id"], name=found["name"], stages=found["lists"],
                    tickets=[dict(id=c["id"], identifier=c["shortLink"], title=c["name"], stage=c["idList"])
                             for c in found["cards"]])

    def ticket(self, ticket):
        with self.channel("ticket") as read:
            card = read({"cardIdOrUrl": self.ari("card", ticket)})
        require(card["id"] == self.ari("card", ticket) and card["boardId"] == self.ari("board", self.scope["board_id"]),
                "Different Trello card or board")
        # An absent history must never look like an empty one.
        require(isinstance(card.get("comments"), list), "Trello returned the card without its comments")
        return dict(id=ticket, stage=self.local("list", card["listId"]), title=card["name"],
                    description=card["description"], url=card.get("shortUrl"), closed=card["closed"],
                    complete=card.get("complete"), comments=card["comments"],
                    more_comments=card.get("commentsHasMore", False))

    def last_move(self, ticket):
        args = {"boardId": self.ari("board", self.scope["board_id"]), "type": ["MOVE_CARD"], "limit": 50}
        with self.channel("history") as read:
            for _ in range(5):
                page = read(args)
                for event in page["activities"]:
                    if event["card"]["id"] == self.ari("card", ticket):
                        return dict(id=event["id"], date=event["date"],
                                    source=self.local("list", event["listBefore"]["id"]),
                                    target=self.local("list", event["listAfter"]["id"]))
                if not page["hasMore"]:
                    return None
                require(page.get("nextCursor"), "Missing board history cursor")
                args["cursor"] = page["nextCursor"]
        raise ReadError("Could not locate the verified handoff in recent board history")

    def member(self):
        with self.channel("member") as read:
            actor = read({})["id"]
        self.check_member(actor)
        return actor

    def move(self, ticket, stage, check):
        with self.channel("move") as send:
            check()
            send({"cardId": self.ari("card", ticket), "listId": self.ari("list", stage)})

    def comment(self, ticket, text, check):
        with self.channel("comment") as send:
            check()
            send({"cardId": self.ari("card", ticket), "text": text})

    def watched(self):
        return reader.running_scope() == self.pair

    def payload(self, snapshot, sample=None):
        """The card and list format read by the coordinator's Trello adapter."""
        data = dict(id=snapshot["id"], name=snapshot["name"], lists=snapshot["stages"],
                    cards=[dict(id=t["id"], idBoard=snapshot["id"], idList=t["stage"], name=t["title"],
                                shortLink=t["identifier"], closed=False) for t in snapshot["tickets"]])
        for key in ("captured_at", "monitor"):
            if key in snapshot:
                data[key] = snapshot[key]
        return data if sample is None else dict(data, simulation=sample)

    def deliver(self, snapshot, sample=None):
        reader.deliver(self.connection, *self.pair, False, self.payload(snapshot, sample))


def earlier_study(policy):
    """Design studies from before the board contract hold full Trello resource names."""
    board = TrelloBoard(dict(board_id=policy["board"], workspace_id=policy["workspace"]), "mcp")
    require(policy["board_ari"] == board.ari("board", policy["board"]), "Different Trello board")
    return board, board.local("card", policy["card"]), board.local("list", policy["list"])

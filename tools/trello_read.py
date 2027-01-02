"""Read or monitor one Trello board without an agent turn."""
import argparse
from datetime import datetime, timezone
from functools import partial
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import board_monitor
from board_auth import oauth_key_token_auth
from board_connections import (MAX_BYTES, Connection, ReadError, codex_apps, https_get,
                               require, select_connection)

ROOT = Path(__file__).resolve().parent.parent


def identity():
    with codex_apps("trello.trelloReadMember", "get_me") as read:
        actor = read({})["id"]
    require(re.fullmatch("ari:cloud:trello::user/[a-f0-9]{24}", actor), "Unknown Trello account")
    return actor


def trello_id(value, kind):
    match = re.fullmatch(r"ari:cloud:trello::" + kind + r"/workspace/([a-f0-9]{24})/([a-f0-9]{24})", value)
    require(match)
    return match.groups()


def from_mcp(board, workspace, read):
    lists, cards, seen = [], [], set()
    cursor = None
    for number in range(20):
        args = {"boardIdOrUrl": f"ari:cloud:trello::board/workspace/{workspace}/{board}",
                "filter": "open", "limit": 50}
        if cursor:
            args["cursor"] = cursor
        page = read(args)
        scope, actual = trello_id(page["board"]["id"], "board")
        require(actual == board, "Wrong board")
        if number == 0:
            name = page["board"]["name"]
        require((scope, page["board"]["name"]) == (workspace, name), "Board changed during read")
        for column in page["lists"]:
            scope, lid = trello_id(column["id"], "list")
            require(scope == workspace)
            lists.append({"id": lid, "name": column["name"]})
            for card in column["cards"]:
                scope, cid = trello_id(card["id"], "card")
                require(scope == workspace and card["closed"] is False)
                require(card.get("boardId") in (None, board, page["board"]["id"]))
                require(card.get("listId") in (None, lid, column["id"]))
                link = re.fullmatch(r"https://trello\.com/c/([A-Za-z0-9]{8})", card["shortUrl"])
                require(link)
                cards.append({"id": cid, "idBoard": actual, "idList": lid, "name": card["name"],
                              "shortLink": link[1], "closed": False})
        if page["hasNextPage"] is False:
            return {"id": board, "name": name, "lists": lists, "cards": cards}
        cursor = page["nextCursor"]
        require(isinstance(cursor, str) and cursor and cursor not in seen, "Incomplete board")
        seen.add(cursor)
    raise ReadError("Too many pages")


def from_rest(board, workspace, read):
    path = (f"/1/boards/{board}?fields=name,idOrganization,closed&lists=open&list_fields=name"
            "&cards=open&card_fields=idBoard,idList,name,shortLink,closed")
    obj = read(path)
    require(obj["id"] == board and obj["idOrganization"] == workspace and obj["closed"] is False,
            "Wrong board, workspace or archived board")
    require(len(obj["cards"]) < 1000, "Board exceeds the single-read pilot limit")
    return {"id": board, "name": obj["name"],
            "lists": [{"id": item["id"], "name": item["name"]} for item in obj["lists"]],
            "cards": [{k: card[k] for k in ("id", "idBoard", "idList", "name", "shortLink", "closed")}
                      for card in obj["cards"]]}


# Trusted provider bindings. Neither board content nor CLI arguments supply URLs,
# tool names, auth headers, or environment-variable references.
CONNECTIONS = {
    "mcp": Connection(partial(codex_apps, "trello.trelloReadCard", "list_by_board"), from_mcp),
    "rest": Connection(partial(https_get, "api.trello.com",
                               oauth_key_token_auth("TRELLO_API_KEY", "TRELLO_TOKEN")), from_rest),
}


def docker_env():
    return {key: value for key, value in os.environ.items()
            if key.upper() not in {"TRELLO_API_KEY", "TRELLO_TOKEN"}}


def running_scope():
    result = subprocess.check_output(
        ["docker", "compose", "exec", "-T", "coordinator", "printenv",
         "HARMONICS_TRELLO_BOARD_ID", "HARMONICS_TRELLO_WORKSPACE_ID"],
        cwd=ROOT, timeout=10, text=True, env=docker_env())
    board, workspace = result.splitlines()
    return board, workspace


def publish(board, workspace, data):
    # Only JSON crosses stdin. No board content is interpolated into commands or paths.
    command = ["docker", "compose", "exec", "-T", "coordinator"]
    require(running_scope() == (board, workspace), "Running coordinator is scoped to a different board")
    subprocess.run(command + ["sh", "-ec", "umask 077; f=$(mktemp /tmp/read.XXXXXX); "
                               'cat > "$f"; mv -f "$f" /tmp/trello-board.json'],
                   input=data, check=True, timeout=15, cwd=ROOT, env=docker_env())


def fetch(connection, board, workspace):
    snapshot = connection.read(board, workspace)
    lists = {item["id"] for item in snapshot["lists"]}
    cards = snapshot["cards"]
    require(len(lists) == len(snapshot["lists"]) and len({item["id"] for item in cards}) == len(cards))
    require(all(c["idBoard"] == board and c["closed"] is False and c["idList"] in lists for c in cards))
    require(snapshot["id"] == board, "Wrong board")
    require(isinstance(snapshot["name"], str) and snapshot["name"].strip())
    require(all(re.fullmatch("[a-f0-9]{24}", item["id"]) for item in snapshot["lists"] + cards))
    require(all(re.fullmatch("[a-zA-Z0-9]{8}", c["shortLink"]) for c in cards))
    require(all(isinstance(item["name"], str) and item["name"].strip()
                for item in snapshot["lists"] + cards))
    require(len({c["shortLink"] for c in cards}) == len(cards))
    return snapshot


def deliver(name, board, workspace, check, snapshot):
    snapshot["captured_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    data = json.dumps(snapshot, ensure_ascii=False).encode()
    require(len(data) <= MAX_BYTES, "Board too large")
    if not check:
        publish(board, workspace, data)
    print(f"[{name}]", "Read" if check else "Imported", len(snapshot["lists"]), "lists and",
          len(snapshot["cards"]), "open cards at", snapshot["captured_at"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--watch", action="store_true", help="Continuously publish read-only snapshots")
    modes.add_argument("--stop", action="store_true", help="Stop the current user's Trello monitor")
    modes.add_argument("--check", action="store_true", help="Read and count only, without Docker")
    parser.add_argument("--connection", "--source", choices=tuple(CONNECTIONS),
                        help="Host connection profile (default: HARMONICS_TRELLO_CONNECTION or mcp)")
    args = parser.parse_args()
    directory = Path.home() / ".harmonics" / "trello-reader"
    if args.stop:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        (directory / "stop").touch()
        print("Stop requested for any active Trello monitor.")
        return
    name = args.connection or os.environ.get("HARMONICS_TRELLO_CONNECTION", "mcp")
    connection = select_connection(CONNECTIONS, name)
    board = os.environ.get("HARMONICS_TRELLO_BOARD_ID", "")
    workspace = os.environ.get("HARMONICS_TRELLO_WORKSPACE_ID", "")
    if not args.check:
        scope = running_scope()
        board, workspace = board or scope[0], workspace or scope[1]
        require(scope == (board, workspace), "Scope differs from the running coordinator")
    require(all(re.fullmatch("[a-f0-9]{24}", v) for v in (board, workspace)), "Set the full board and workspace IDs")
    read = partial(fetch, connection, board, workspace)
    send = partial(deliver, name, board, workspace, args.check)
    if args.check:
        send(read())
        return

    def scoped_read():
        require(running_scope() == (board, workspace), "Coordinator scope changed. Monitor stopped.")
        return read()

    with board_monitor.exclusive(directory) as stop:
        if args.watch:
            board_monitor.watch(name, scoped_read, send, stop)
        else:
            send(read())


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        # Never print board payloads, tokens, connector errors or response bodies.
        print(str(error) if isinstance(error, ReadError) else "Import failed (" + type(error).__name__ + ")",
              file=sys.stderr)
        sys.exit(1)

"""Exercise a real coordinator with fake board I/O in a disposable, offline container."""
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import tempfile
import time

from unittest.mock import patch

import clock_workers
from stage_flow import Handoffs, Journal, route_names
from test_clock_workers import codex, claude


def docker(*args, data=b""):
    return subprocess.run(["docker", *args], input=data, stdout=subprocess.PIPE, timeout=30,
                          check=True).stdout.decode().strip()


def decide(container, payload):
    docker("exec", "-i", container, "sh", "-ec",
           "cat >/tmp/sample && mv /tmp/sample /tmp/trello-board.json", data=json.dumps(payload).encode())
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            response = docker("exec", container, "bash", "-ec",
                              "exec 3<>/dev/tcp/127.0.0.1/4000; "
                              "printf 'GET /api/v1/state HTTP/1.0\\r\\nHost: localhost\\r\\nConnection: close\\r\\n\\r\\n' >&3; "
                              "cat <&3")
        except subprocess.CalledProcessError:
            time.sleep(1)
            continue
        state = json.loads(response.split("\r\n\r\n", 1)[1])
        assert state["counts"] == {"running": 0, "retrying": 0, "blocked": 0}
        plan = state["board"].get("flow")
        if plan and plan.get("sample") == payload["simulation"]["sample"]:
            return plan
        time.sleep(1)
    raise TimeoutError("Missing coordinator decision")


def run(container, route, grant, path, worker=None):
    columns = [{"id": row["id"], "name": row["stage"]} for row in grant["lists"]]
    card = {"idBoard": grant["board"], "id": grant["card"], "name": grant["title"],
            "closed": False, "shortLink": "Test0001"}
    names = route_names(route)
    moves = []
    for index, current in enumerate(names):
        # Reload the journal at every step, including pending writes.
        flow = Handoffs(route, Journal(path, [route, grant]), worker)
        sample = flow.observe(card["shortLink"], current)
        payload = {"name": "Example", "id": grant["board"], "lists": columns, "simulation": sample,
                   "cards": [dict(card, idList=columns[index]["id"])],
                   "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        plan = decide(container, payload)
        print(current, plan["status"], plan["actor"], flush=True)
        if worker and 2 <= index < len(names) - 1:
            assert plan["status"] == "work" and plan["current"] == current
            assert flow.apply(sample, plan, names.index, moves.append)
            flow = Handoffs(route, Journal(path, [route, grant]), worker)
            sample = flow.observe(card["shortLink"], current)
            plan = decide(container, dict(payload, simulation=sample))
            print(current, plan["status"], len(plan["reports"]), "verified reports", flush=True)
        assert plan["current"] == current
        assert plan["status"] == ("waiting" if index == 0 else "human" if index == len(names)-1 else "move")
        flow.apply(sample, plan, names.index, moves.append)
        assert moves == names[2:index+2]
    assert flow.complete and len(flow.events) == len(names)-2


def main():
    examples = Path(__file__).resolve().parent.parent / "examples"
    route = json.loads((examples / "workflow.example.json").read_text())
    grant = json.loads((examples / "grant.example.json").read_text())
    container = docker("run", "--rm", "-d", "--network", "none", "--read-only", "--cap-drop", "ALL",
                       "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777",
                       "-e", "HARMONICS_TRELLO_BOARD_ID=" + grant["board"],
                       "harmonics:local", "/app/WORKFLOW.trello.md")
    try:
        with tempfile.TemporaryDirectory() as temp:
            run(container, route, grant, Path(temp) / "test.json")
            # Only the process boundary is mocked. Exercise both real report formats in both roles
            # through the host validator, the coordinator and the public state API.
            for actors, replies in ((clock_workers.ACTORS, [codex(), claude()]),
                                    (clock_workers.ACTORS[::-1], [claude(None), codex(verdict="pass")])):
                for step, actor in zip(route["steps"], actors, strict=True):
                    step["worker"] = actor
                with patch.object(clock_workers, "invoke", side_effect=replies) as invoke:
                    run(container, route, grant, Path(temp) / (actors[0].split()[0] + ".json"),
                        lambda i, reports: clock_workers.execute(i, reports, 60, actors=actors))
                    assert invoke.call_count == 2
    finally:
        docker("stop", "-t", "3", container)


if __name__ == "__main__":
    main()

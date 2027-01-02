"""A fixed, tool-free calculation and review. No board or workflow text enters a prompt."""
from datetime import datetime, timezone
import json
import re
import subprocess
from uuid import UUID

import worker_cli
from board_connections import ReadError, require

# Index order matches worker_cli. A drill may assign either CLI to either step.
ACTORS = ("Codex CLI", "Claude CLI")
SAMPLES = (120001, 120000, 119999, 999, 1, 0)
CODEX_MODEL = "gpt-6.2-sol"
MODELS = (CODEX_MODEL, "sonnet")
EFFORT = "low"
TASK = ("Do not use tools or files. For the milliseconds " + json.dumps(SAMPLES) +
        " in order, round each positive duration UP to the next whole second "
        "(keep exact whole seconds unchanged). Format as MM:SS with two digits per field. "
        "Use the exact string Time! at zero. Reply only with a single JSON object, no Markdown. ")
KEEP = worker_cli.KEEP
SYSTEM = "Answer the fixed calculation only. Do not use any tools. Return only one JSON object."


def order(steps):
    """Check the two assigned workers. They always come from different providers."""
    actors = tuple(step["worker"] for step in steps)
    require(len(actors) == 2 and set(actors) == set(ACTORS), "Assign one step to each CLI, in either order")
    return actors


def parse(index, output):
    return claude_reply(output) if index else codex_reply(output)


def expected(ms):
    minutes, seconds = divmod((ms + 999) // 1000, 60)
    return f"{minutes:02}:{seconds:02}" if ms else "Time!"


def command(index):
    return worker_cli.command(index, MODELS[index], EFFORT, SYSTEM)


def invoke(index, prompt, timeout):
    return worker_cli.invoke(command(index), prompt, timeout)


def codex_reply(output):
    return worker_cli.codex_reply(output, CODEX_MODEL)


def claude_reply(output):
    return worker_cli.claude_reply(output, "claude-sonnet-[a-z0-9.-]+")


FORMATS = {"MM:SS": "two digit minutes and seconds", "M:SS": "unpadded minutes, two digit seconds",
           "seconds": "total whole seconds as digits, without suffix",
           "seconds_s": "total whole seconds as digits with lowercase s suffix",
           "MM:SS.s": "two digit minutes and seconds with one decimal place"}
LABELS = ("Time!", "Time's up!", "Time’s up!", "Time Up!", "Time", "TIME!", "TIME'S UP!",
          "Game Over!", "Game Over", "End!", "Done!", "Stop!", "Finish!", "Expired!", "GO!", "00:00", "0:00", "0")


def defaults():
    return {"format": "MM:SS", "zero": "Time!", "colors": ["#FFFFFF"] * len(SAMPLES)}


def valid(display):
    return (isinstance(display, dict) and set(display) == set(defaults()) and
            isinstance(display["format"], str) and display["format"] in FORMATS and display["zero"] in LABELS and
            isinstance(display["colors"], list) and len(display["colors"]) == len(SAMPLES) and
            all(isinstance(c, str) and re.fullmatch("#[A-Fa-f0-9]{6}", c) for c in display["colors"]))


def render(ms, display):
    if not ms:
        return display["zero"]
    fmt = display["format"]
    if fmt == "MM:SS.s":
        minutes, ticks = divmod((ms + 99) // 100, 600)
        return f"{minutes:02}:{ticks // 10:02}.{ticks % 10}"
    if fmt.startswith("seconds"):
        return str((ms + 999) // 1000) + ("s" if fmt == "seconds_s" else "")
    if fmt == "M:SS":
        return expected(ms).removeprefix("0")
    return expected(ms)


def execute(index, reports, timeout, display=None, actors=ACTORS):
    require(index == len(reports) and index in (0, 1), "Unexpected worker order")
    require(display is None or valid(display), "Invalid clock display")
    provider = ACTORS.index(order([dict(worker=a) for a in actors])[index])
    answers = [render(ms, display) if display else expected(ms) for ms in SAMPLES]
    payload = {"values": answers}
    prompt = TASK
    if display:
        unit = "tenth of a second" if display["format"] == "MM:SS.s" else "second"
        prompt = ("No tools or files. For these milliseconds in order " + json.dumps(SAMPLES) +
                  " round positive durations up to the nearest " + unit + " (leave exact multiples unchanged). "
                  "Format as " + FORMATS[display["format"]] + ". At zero use exactly " + json.dumps(display["zero"]) +
                  ". Assign these exact color codes to the six samples in order: " + json.dumps(display["colors"]) +
                  '. Reply only with JSON. Include "colors" as an array with those six codes in order. ')
        payload["colors"] = display["colors"]
    if index == 0:
        prompt += 'Include "values" with an array of six strings. No additional keys.'
    else:
        require(reports[0]["actor"] == actors[0] and all(reports[0].get(k) == v for k, v in payload.items()),
                "Unverified calculation")
        prompt += ("Independently recalculate every value and check this candidate: " +
                   json.dumps(payload) + '. Include "values" for your own array and "verdict", either '
                   '"pass" if all six agree or "fail" otherwise. No additional keys.')
    try:
        session, model, result = parse(provider, invoke(provider, prompt, timeout))
        require(result == (payload if index == 0 else dict(payload, verdict="pass")),
                "Calculation or independent review failed")
        session = str(UUID(session))
    except (AttributeError, KeyError, TypeError, IndexError, ValueError, OSError, subprocess.SubprocessError):
        raise ReadError("Worker unavailable, timed out or returned invalid data") from None
    return {"actor": ACTORS[provider], "model": model, "basis": "reported" if provider else "requested",
            "session": session, "result": "pass", "effort": EFFORT, **payload,
            "finished": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "summary": " | ".join(f"{ms}ms={value}" for ms, value in zip(SAMPLES, answers))}

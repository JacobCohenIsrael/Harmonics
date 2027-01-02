"""Test results and matched renders from a Unity Editor. Pure file checks, no Editor access."""
import html
import json
import struct
import xml.etree.ElementTree as ET
import zlib

from board_connections import require
from development import atomic, digest, safe_path


def background(root, policy):
    """Only explicitly pinned, unrelated tracked assets may remain unstaged."""
    preserved = policy.get("design", {}).get("preserve", {})
    for name, expected in preserved.items():
        require(name.startswith("Assets/") and name.endswith(".asset") and
                name not in policy["files"] + policy["context"] and
                digest(safe_path(root, name, 64000000).read_bytes()) == expected,
                "Pre-existing worktree edits changed")
    return set(preserved)


def sources(policy):
    files, context = policy["files"], policy["context"]
    require(((len(files) == 1 and files[0].startswith("Assets/") and files[0].endswith(".prefab"))
             if "design" in policy else all(n.endswith(".cs") and n.startswith("Assets/") for n in files)) and
            all(n.endswith((".md", ".cs")) for n in context), "Invalid source scope")


def png(path):
    data = path.read_bytes()
    require(data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) <= 10_000_000, "Invalid PNG")
    pos, pixels, dim = 8, bytearray(), None
    while pos + 12 <= len(data):
        length = int.from_bytes(data[pos:pos+4], "big")
        kind = data[pos+4:pos+8]
        end = pos + 8 + length
        require(end + 4 <= len(data) and zlib.crc32(data[pos+4:end]) == int.from_bytes(data[end:end+4], "big"),
                "Broken PNG chunk")
        if kind == b"IHDR":
            dim = struct.unpack(">II", data[pos+8:pos+16])
        if kind == b"IDAT":
            pixels.extend(data[pos+8:end])
        pos = end + 4
        if kind == b"IEND":
            require(pos == len(data) and dim and 32 <= min(dim) and max(dim) <= 8192 and pixels, "Incomplete image")
            return dict(size=list(dim), sha256=digest(data), image=digest(bytes(pixels)))
    raise ValueError("Incomplete PNG")


def passed(xml, required):
    require(required and xml.stat().st_size <= 10_000_000, "Missing test specification or oversized results")
    if xml.suffix == ".json":
        rows = [json.loads(row) for row in xml.read_text(encoding="utf-8-sig").splitlines() if row.strip()]
        require(rows and all(row["status"] == "Passed" for row in rows) and
                set(required) <= {row["fullName"] for row in rows}, "Focused Unity Pipeline tests did not pass")
        return dict(count=len(rows), sha256=digest(xml.read_bytes()))
    root = ET.parse(xml).getroot()
    cases = root.findall(".//test-case")
    require(root.get("result") == "Passed" and cases and all(x.get("result") == "Passed" for x in cases)
            and set(required) <= {x.get("fullname") for x in cases}, "Required Unity tests did not pass")
    return dict(count=len(cases), sha256=digest(xml.read_bytes()))


def test_file(folder, policy, stem):
    return folder / (stem + (".json" if policy.get("pipeline") else ".xml"))


def evidence(folder, policy):
    pair = [png(folder / (stage+".png")) for stage in ("before", "after")]
    require(pair[0]["size"] == pair[1]["size"] and pair[0]["image"] != pair[1]["image"],
            "Matched, distinct images required")
    results = passed(test_file(folder, policy, "tests"), policy["tests"])
    return dict(before=pair[0], after=pair[1], tests=results)


def comparison(folder, policy, revision):
    parts = "".join(f'<figure><figcaption>{s.title()}</figcaption><img src="{s}.png" alt="{s}"></figure>'
                    for s in ("before", "after"))
    page = ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            '<title>Playtest evidence</title><style>body{margin:5vw;background:#101622;color:#eef2ff;'
            'font:18px system-ui}figure{margin:0}main{display:grid;gap:24px;grid-template-columns:'
            'repeat(auto-fit,minmax(min(360px,100%),1fr))}img{display:block;width:100%;margin-top:12px}'
            'small{color:#adc5ed}</style><small>HARMONICS / PLAYTEST</small><h1>' + html.escape(policy["title"]) +
            '</h1><p>' + html.escape(policy["capture"]) + '</p><main>' + parts +
            '</main><p>Base ' + policy["base"][:12] + ' · Patch ' + revision[:12] + '</p>')
    atomic(folder / "comparison.html", page.encode())

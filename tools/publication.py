"""Offline publication gate. Never print private matches, blob contents or paths."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HOME = Path.home() / ".harmonics"
MAX_FILE = 2_000_000
MAX_BATCH = 32_000_000


class Blocked(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Blocked(reason)


def git(*args, data=b""):
    return subprocess.run(["git", *args], input=data, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, check=True).stdout


def private_rules():
    # This file is deliberately required even when the local deny list is empty.
    terms = json.loads((HOME / "publication.json").read_text(encoding="utf-8-sig"))["deny"]
    require(isinstance(terms, list), "invalid publication policy")
    for path in (HOME / "projects").glob("*.json"):
        profile = json.loads(path.read_text(encoding="utf-8-sig"))
        terms.extend(profile["scope"].values())
    require(all(isinstance(t, str) and t.strip() for t in terms), "invalid private rule")
    return [re.compile(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])" if len(t) <= 3
                       else re.escape(t), re.I) for t in terms]


def check_text(data, rules):
    require(b"\0" not in data, "binary content needs separate review")
    text = data.decode("utf-8")
    require(not any(rule.search(text) for rule in rules), "private project reference")
    # Template URLs and reserved synthetic fixtures only.
    links = re.findall(r"(?i)\btrello\.com/(?:b|c|invite)/([a-z0-9_-]+)", text)
    require(all(link in {"ABcd1234", "AbCd1234"} for link in links), "board or card URL")
    ids = re.findall(r"(?i)(?<![0-9a-f])[0-9a-f]{24}(?![0-9a-f])", text)
    require(all(len(set(value)) == 1 for value in ids), "possible tracker identifier")
    require(not re.search(r"(?i)\b(?:trello_(?:api_key|token)|api[_-]?key|access_token)\b[\"']?\s*[:=]\s*[\"']?[a-z0-9_./+-]{16,}", text),
            "possible embedded credential")


def secrets(data):
    exe = HOME / "bin" / ("gitleaks.exe" if os.name == "nt" else "gitleaks")
    command = str(exe) if exe.is_file() else shutil.which("gitleaks")
    require(command, "install Gitleaks before publishing")
    # Isolate the scanner from repository allowlists and user configuration.
    with tempfile.TemporaryDirectory() as empty:
        result = subprocess.run([command, "stdin", "--redact=100", "--no-banner", "--ignore-gitleaks-allow"],
                                cwd=empty, input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env={k: v for k, v in os.environ.items() if not k.upper().startswith("GITLEAKS")},
                                timeout=90)
    require(result.returncode == 0, "Gitleaks found a possible secret or could not finish")


def check_paths(paths):
    if not paths:
        return
    result = subprocess.run(["git", "check-ignore", "--no-index", "--stdin", "-z"],
                            input=b"\0".join(paths) + b"\0", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    require(result.returncode == 1 and not result.stdout, "ignored or private file in Git")


def scan(base, revision, metadata, rules):
    # Inspect Git objects, including staged bytes that differ from the worktree.
    args = ["diff-index", "--cached", base] if revision is None else [
        "diff-tree", "--no-commit-id", "-r", base, revision]
    raw = git(*args, "--raw", "--no-abbrev", "--no-renames", "-z", "--")
    fields = raw.split(b"\0")
    require(len(fields) % 2 == 1 and not fields[-1], "invalid change list")
    paths, blobs = [], []
    for info, name in zip(fields[::2], fields[1::2]):
        _, mode, _, oid, status = info.split()
        if status == b"D":
            continue
        require(mode in (b"100644", b"100755"), "non-regular file")
        paths.append(name)
        blobs.append(oid)
    check_paths(paths)
    parts = [metadata, *paths]
    if blobs:
        request = b"\n".join(blobs) + b"\n"
        sizes = git("cat-file", "--batch-check=%(objectsize)", data=request).splitlines()
        require(len(sizes) == len(blobs) and max(map(int, sizes)) <= MAX_FILE and
                sum(map(int, sizes)) <= MAX_BATCH, "large change needs separate review")
        stream = git("cat-file", "--batch", data=request)
        offset = 0
        for oid, size in zip(blobs, sizes):
            end = stream.index(b"\n", offset)
            require(stream[offset:end] == oid + b" blob " + size, "invalid Git blob")
            offset = end + 1 + int(size)
            parts.append(stream[end + 1:offset])
            offset += 1
    for part in parts:
        check_text(part, rules)
    secrets(b"\n".join(parts) + b"\n")
    return len(paths)


def outgoing(remote, lines, rules):
    checked = set()
    for line in lines:
        _, tip, ref, old = line.split()
        if not tip.strip("0"):
            continue
        require(ref.startswith("refs/heads/"), "only branch publication is supported")
        check_text(ref.encode(), rules)
        if not old.strip("0"):
            # A new branch has no remote tip. Use the existing public trunk.
            require(re.fullmatch(r"[a-zA-Z0-9_.-]+", remote), "use a named remote")
            old = git("rev-parse", "--verify", "refs/remotes/" + remote + "/main^{commit}").decode().strip()
        commits = git("rev-list", "--reverse", old + ".." + tip).decode().splitlines()
        for commit in commits:
            if commit in checked:
                continue
            parent = git("rev-parse", "--verify", commit + "^1").decode().strip()
            scan(parent, commit, ref.encode() + b"\n" + git("cat-file", "commit", commit), rules)
            checked.add(commit)
    return len(checked)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["staged", "message", "push"])
    parser.add_argument("argument", nargs="?")
    args = parser.parse_args()
    rules = private_rules()
    if args.mode == "staged":
        identity = git("var", "GIT_AUTHOR_IDENT") + git("var", "GIT_COMMITTER_IDENT")
        count = scan("HEAD", None, identity, rules)
        print(f"Checked {count} staged files.")
    elif args.mode == "message":
        message = Path(args.argument).read_bytes()
        check_text(message, rules)
        secrets(message)
    else:
        count = outgoing(args.argument, sys.stdin, rules)
        print(f"Checked {count} outgoing commits.")


if __name__ == "__main__":
    try:
        main()
    except Blocked as error:
        sys.exit(f"Publication blocked. {error}.")
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
        sys.exit("Publication blocked. Check the private policy, Git objects and scanner setup.")

"""Exercise Git index and outgoing history in temporary repositories."""
from contextlib import chdir
import json
import os
from pathlib import Path
import tempfile
from unittest import TestCase, mock

import publication as gate


class PublicationTest(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.enterContext(mock.patch.object(gate, "HOME", root))
        (root / "projects").mkdir()
        (root / "publication.json").write_text(json.dumps({"deny": ["example-client"]}))
        (root / "projects/demo.json").write_text(json.dumps({"scope": {"board": "tenant-12345"}}))
        self.rules = gate.private_rules()
        self.enterContext(mock.patch.dict(os.environ, {k: v for k, v in os.environ.items()
                                                      if not k.startswith("GIT_")}, clear=True))
        self.enterContext(chdir(root))
        gate.git("init", "-q", "-b", "main")
        gate.git("config", "user.name", "Example")
        gate.git("config", "user.email", "demo@example.invalid")
        gate.git("config", "commit.gpgsign", "false")
        gate.git("config", "core.hooksPath", ".empty-hooks")
        Path(".gitignore").write_text(".env*\n")
        gate.git("add", ".gitignore")
        gate.git("commit", "-qm", "base")

    def test_staged_bytes_and_private_scope_are_checked_even_after_worktree_changes(self):
        for term in ["example-client", "TENANT-12345", "https://trello.com/" + "b/" + "Demo1234"]:
            Path("readme").write_text(term)
            gate.git("add", "readme")
            Path("readme").write_text("clean")
            with self.assertRaises(gate.Blocked) as exc:
                gate.scan("HEAD", None, b"", self.rules)
            self.assertNotIn(term, str(exc.exception))

    def test_forced_ignored_file_is_blocked(self):
        Path(".env.local").write_text("test")
        gate.git("add", "-f", ".env.local")
        with self.assertRaisesRegex(gate.Blocked, "ignored"):
            gate.scan("HEAD", None, b"", self.rules)

    def test_unsafe_intermediate_commit_is_blocked_even_after_removal(self):
        base = gate.git("rev-parse", "HEAD").decode().strip()
        gate.git("update-ref", "refs/remotes/origin/main", base)
        Path("readme").write_text("example-client")
        gate.git("add", "readme")
        gate.git("commit", "-qm", "add")
        Path("readme").write_text("clean")
        gate.git("commit", "-qam", "remove")
        tip = gate.git("rev-parse", "HEAD").decode().strip()
        for old in [base, "0"*40]:
            with self.assertRaisesRegex(gate.Blocked, "private project"):
                gate.outgoing("origin", [f"HEAD {tip} refs/heads/feature {old}"], self.rules)

    def test_ref_names_and_messages_are_checked(self):
        with self.assertRaises(gate.Blocked):
            gate.outgoing("origin", ["HEAD abc refs/heads/example-client abc"], self.rules)
        with self.assertRaises(gate.Blocked):
            gate.check_text(b"fix for example-client", self.rules)

    @mock.patch("publication.shutil.which", return_value=None)
    def test_missing_scanner_blocks_publication(self, _which):
        with self.assertRaises(gate.Blocked):
            gate.secrets(b"hello")

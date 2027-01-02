"""Project profiles and publication controls, with synthetic data only."""
import json
import os
from pathlib import Path
import tempfile
from unittest import TestCase, mock

import project
from board_connections import ReadError


class ProjectTest(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        patch = mock.patch.object(project, "HOME", self.home)
        patch.start()
        self.addCleanup(patch.stop)
        (self.home / "projects").mkdir()
        self.path = self.home / "projects" / "demo.json"
        self.data = json.loads((project.ROOT / "examples/project.example.json").read_text())
        self.path.write_text(json.dumps(self.data))

    @mock.patch.dict(os.environ, {"HARMONICS_TRELLO_BOARD_ID": "c"*24, "TRELLO_TOKEN": "test"})
    @mock.patch("project.subprocess.run")
    def test_project_scope_overrides_shell_and_credentials_stay_off_docker(self, run):
        project.run("demo", "up")
        env = run.call_args.kwargs["env"]
        self.assertNotIn("TRELLO_TOKEN", env)
        self.assertEqual(env["HARMONICS_TRELLO_BOARD_ID"], "a"*24)
        self.assertNotIn("a"*24, str(run.call_args.args))
        project.run("demo", "watch")
        self.assertEqual(run.call_args.args[0][-1], "--watch")
        self.assertEqual(run.call_args.kwargs["env"]["HARMONICS_TRELLO_CONNECTION"], "mcp")

    @mock.patch("project.subprocess.run")
    def test_second_project_uses_independent_settings(self, run):
        self.data["scope"]["board_id"] = "d"*24
        self.data["connection"] = "rest"
        self.path.with_name("second.json").write_text(json.dumps(self.data))
        project.run("second", "read")
        project.run("demo", "read")
        first, second = [call.kwargs["env"] for call in run.call_args_list]
        self.assertEqual(first["HARMONICS_TRELLO_BOARD_ID"], "d"*24)
        self.assertEqual(second["HARMONICS_TRELLO_BOARD_ID"], "a"*24)
        self.assertEqual(first["HARMONICS_TRELLO_CONNECTION"], "rest")

    @mock.patch("project.subprocess.run")
    def test_unknown_scope_provider_connection_or_command_stops_before_execution(self, run):
        for change in [{"scope": {}}, {"scope": dict(self.data["scope"], token="test")},
                       {"provider": "../outside"}, {"connection": "other"}, {"command": "other"}]:
            self.path.write_text(json.dumps(dict(self.data, **change)))
            with self.assertRaises(ReadError):
                project.run("demo", "watch")
        with self.assertRaises(ReadError):
            project.run("../demo", "up")
        run.assert_not_called()

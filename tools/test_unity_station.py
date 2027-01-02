"""The native runner cannot change task, preview or provider through board data."""
import tempfile
from pathlib import Path
from unittest import TestCase, mock

from board_connections import ReadError
import development as dev
from development_shift import grant_key
from test_development import image, SOURCE
import unity_evidence
import unity_station as station


class NativeTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (root/"before.png").write_bytes(image((0,0,0)))
        (root/"change.diff").write_bytes(b"example")
        self.shift = mock.Mock(folder=root, names=["Q", "Ready", "Work"], route={"gate": "Test"},
                               p=dict(pipeline=True, tests=["Class.method"], claude=dict(model="example",effort="medium"),
                                      codex=dict(model="other",effort="medium"),
                                      route=dict(queue="Q",trigger="Ready",gate="Test",steps=[
                                          dict(stage=stage, worker="Auto") for stage in ("Work","Review")])),
                               s=dict(applied=1, consumed=dict(apply={}), binding="fixture", updated=dev.hashes(SOURCE),
                                      original=dict(before=unity_evidence.png(root/"before.png")), patch=dev.digest("example")))
        self.shift.flow.events = [dict()]
        self.shift.name = "fixture"
        self.shift.checkout.snapshot.return_value = SOURCE
        self.plan = station.plan(self.shift, b"trusted", 12, 34, "Class")
        self.key = grant_key(self.shift.name, self.shift.p, self.shift.s, "verify-and-review", self.plan)

    def test_no_implicit_permission(self):
        with mock.patch("unity_station.editor") as call:
            for change in (dict(port=10), dict(pid=1), dict(patch="other"), dict(test_filter="X")):
                with self.assertRaises(ReadError):
                    station.run(self.shift, dict(self.plan, **change), b"trusted", self.key)
            with self.assertRaises(ReadError):
                station.run(self.shift, self.plan, b"different", self.key)
            call.assert_not_called()

    def test_failed_tests_block_review_and_retry(self):
        with mock.patch("unity_station.editor", return_value=b'{"status":"Failed"}'):
            with self.assertRaises(ReadError):
                station.run(self.shift, self.plan, b"trusted", self.key)
        self.shift.execute.assert_not_called()
        with self.assertRaises(ReadError):
            station.plan(self.shift, b"trusted", 12, 34, "Class")

    def test_independent_review_precedes_handoff(self):
        def editor(shift, scope, *args):
            if args[0] == "test":
                return b'{"status":"Passed","fullName":"Class.method"}'
            (shift.folder/"after.png").write_bytes(image((1,2,3)))
            return b'captured'

        def inputs(op):
            return dict(patch=self.plan["patch"], source=self.plan["source"],
                        evidence=unity_evidence.evidence(self.shift.folder, self.shift.p))

        self.shift.inputs.side_effect = inputs
        with mock.patch("unity_station.editor", side_effect=editor):
            station.run(self.shift, self.plan, b"trusted", self.key)
        self.assertEqual([c.args[0] for c in self.shift.execute.call_args_list], ["review", "handoff"])
        self.assertIn("finished", self.shift.s["station"])

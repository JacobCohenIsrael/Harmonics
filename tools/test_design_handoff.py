import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from board_connections import ReadError
import design_handoff as handoff
import development as dev


class HandoffTests(TestCase):
    def setUp(self):
        self.style = dict(size=42, ink="111111", panel="FEDCBA", bold=True, sprite="sample")
        self.approved = dict(slot="A", values=self.style, images={"A0":"first","A1":"second"})
        self.policy = dict(design=dict(original={}, approved=self.approved))

    def test_exact_typed_proposal_only(self):
        handoff.exact({"apply":self.style}, self.policy["design"])
        for wrong in [dict(self.style,bold=1),dict(self.style,ink="111112"),dict(self.style,extra="cmd")]:
            with self.assertRaises(ReadError):
                handoff.exact({"apply":wrong},self.policy["design"])
        with self.assertRaises(ReadError):
            handoff.exact({"apply":self.style,"edits":[]},self.policy["design"])

    def test_both_renders_must_match(self):
        rows = [dict(self.style, key=n, lines=1, clipped=False, hidden=True, pointSize=42) for n in range(2)]
        for right in (True, False):
            with mock.patch("unity_evidence.png",side_effect=[dict(sha256="first"),dict(sha256="second" if right else "other")]):
                if right:
                    handoff.validate_pair(Path("."),self.policy,"after",json.dumps(rows))
                else:
                    with self.assertRaises(ReadError):
                        handoff.validate_pair(Path("."),self.policy,"after",json.dumps(rows))

    def test_serializer_guard(self):
        src=b"--- !u!114 &10\n  m_Color: old\n--- !u!114 &11\n  m_Color: old\n"
        allowed={"10":["m_Color"]}
        handoff.check_diff(src,src.replace(b"old",b"new",1),allowed)
        for other in [src,src.replace(b"old",b"new"),src+b"  m_Color: value",src.replace(b"m_Color",b"m_Target")]:
            with self.assertRaises(ReadError):
                handoff.check_diff(src, other, allowed)

    def test_preexisting_work_cannot_change_or_be_in_scope(self):
        with TemporaryDirectory() as directory:
            root=Path(directory).resolve()
            key="Assets/other.asset"
            (root/"Assets").mkdir()
            (root/key).write_bytes(b"test")
            p=dict(design=dict(preserve={key:dev.digest(b"test")}),files=[],context=[])
            self.assertEqual(dev.permitted_background(root,p),{key})
            with self.assertRaises(ReadError):
                dev.permitted_background(root,dict(p,files=[key]))
            (root/key).write_bytes(b"different")
            with self.assertRaises(ReadError):
                dev.permitted_background(root,p)

    def test_read_only_asset_dependency(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            name = "Fonts & Materials/file.asset"
            (root/name).parent.mkdir()
            (root/name).write_bytes(b"font")
            self.assertEqual(dev.safe_path(root,name,dependency=True),root/name)
            for path, flag in [(name,False),("../"+name,True),("/"+name,True)]:
                with self.assertRaises(ReadError):
                    dev.safe_path(root,path,dependency=flag)

    def test_operator_can_move_card_between_polls(self):
        from standalone import Live
        import time
        job=mock.Mock(names=["Backlog","Ready"], info={"card_url":"https://trello.com/c/ABcd1234"})
        job.ui.deadline=time.time()+80
        job.observe_board.side_effect=[({"ticket":"ABcd1234"},{"status":"waiting","current":"Backlog"}),
                                       ({"ticket":"ABcd1234"},{"status":"move","current":"Ready"})]
        Live.watch(job)
        job.validate.assert_called_once_with("Ready")
        job.ui.stop.wait.assert_called_once()

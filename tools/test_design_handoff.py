import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from board_connections import ReadError
import design_handoff as handoff
from design_station import Study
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

    def study(self, model="model-a", actor="Codex CLI", **fields):
        study = Study.__new__(Study)
        study.p = dict(dict(profile=dict(model=model,effort="low"),brief="B"),**fields)
        study.options = lambda: dict(meta=dict(actor=actor,model=model))
        return study

    def test_design_author_cannot_review_its_own_design(self):
        policy = dict(design=dict(study="s"))
        reviewer = dict(actor="Codex CLI",model="model-a-2026-01-01")
        for study in (self.study(),self.study(provider="codex"),self.study(actor="Claude CLI",provider="claude")):
            with mock.patch.object(handoff,"Study",return_value=study):
                with self.assertRaisesRegex(ReadError,"wrote the design"):
                    handoff.independent(policy,reviewer)
                handoff.independent(policy,dict(reviewer,model="model-b"))
        # A receipt from another CLI cannot pass as the Codex default.
        with mock.patch.object(handoff,"Study",return_value=self.study(actor="Claude CLI")), self.assertRaises(ReadError):
            handoff.independent(policy,dict(reviewer,model="model-b"))
        roles = dict(codex=dict(model="model-a",effort="low"),claude=dict(model="model-b",effort="low"),
                     route=dict(queue="Q",trigger="T",gate="G",steps=[dict(stage="Make",worker="Claude CLI"),
                                                                      dict(stage="Check",worker="Codex CLI")]))
        with mock.patch.object(handoff,"Study",return_value=self.study()), \
             mock.patch.object(handoff,"selected",return_value=self.approved), \
             self.assertRaisesRegex(ReadError,"wrote the design"):
            handoff.verify(dict(roles,design=dict(study="s",approved=self.approved)))

    def test_new_study_names_an_exact_author(self):
        for study in (self.study(),self.study(provider="other"),self.study(model="opus",provider="claude"),
                      self.study(provider="claude",profile=None)):
            study.check = mock.Mock()
            with mock.patch.object(dev,"session") as session, self.assertRaises(ReadError):
                study.propose(dev.digest(study.p))
            session.assert_not_called()
            study.check.assert_not_called()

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
        job.board.identifier.return_value="ABcd1234"
        job.observe_board.side_effect=[({"ticket":"ABcd1234"},{"status":"waiting","current":"Backlog"}),
                                       ({"ticket":"ABcd1234"},{"status":"move","current":"Ready"})]
        Live.watch(job)
        job.validate.assert_called_once_with("Ready")
        job.ui.stop.wait.assert_called_once()

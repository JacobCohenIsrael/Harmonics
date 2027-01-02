import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
import design_station as design
from station_web import Panel
from board_connections import ReadError


def proposals():
    return {key: dict(name=key, reason="Tradeoff", ink=ink, panel=bg, size=46, bold=True)
            for key, ink, bg in [("A","111111","FFFFFF"),("B","EEEEEE","333333"),("C","553344","FFFFDD")]}


class TestDesign(unittest.TestCase):
    def test_only_typed_values_enter_preview(self):
        styles = proposals()
        styles["C"]["reason"] = "<untrusted text>"
        self.assertEqual(design.values(styles)[2],"553344,FFFFDD,46,1")
        for key, value in [("size", True), ("ink", "ABCDEF;"), ("bold", "true"), ("script", "whatever")]:
            styles = proposals()
            styles["B"][key] = value
            with self.assertRaises(ReadError):
                design.values(styles)

    def test_selection_is_single_use_and_cannot_grant_writes(self):
        panel = Panel({})
        request = dict(binding="test",nonce="first")
        panel.update(mode="waiting",gate=dict(request,kind="design",action="Choose"))
        for wrong in [dict(choice="D"),dict(choice="A",publish=True),dict(choice="A",nonce="old"),{}]:
            with self.assertRaises(ReadError):
                panel.decide(request | wrong)
        panel.decide(dict(request,choice="none"))
        with self.assertRaises(ReadError):
            panel.decide(dict(request,choice="A"))

    def test_choice_matches_rendered_size_and_rechecks_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            study=design.Study.__new__(design.Study)
            study.folder=Path(tmp)
            study.p=dict(card="test",base="base")
            study.ui=Panel({})
            study.ui.ask=Mock(return_value={"choice":"A"})
            study.check=Mock(side_effect=ReadError("changed"))
            study.images=Mock(return_value={})
            data=dict(meta={},options=proposals())
            study.options=Mock(return_value=data)
            render=dict(options=design.dev.digest(data),images={},rendered="now",checks=[dict(key="A0",pointSize=42)])
            (study.folder/"renders.json").write_text(json.dumps(render))
            with self.assertRaises(ReadError):
                study.review()
            file=study.folder/"selection.json"
            self.assertFalse(file.exists())
            study.check=Mock()
            study.review()
            result=json.loads(file.read_bytes())
            self.assertEqual(result["style"]["size"],42)
            self.assertEqual(result["permission"],"preference-only")
            study.review()
            self.assertEqual(study.ui.ask.call_count,2)

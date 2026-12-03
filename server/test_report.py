import pathlib
import runpy

import pytest

R = runpy.run_path(str(pathlib.Path(__file__).parent.parent / ".claude/skills/sap-analysis/report.py"))


def test_report_scales_bars_and_escapes_sap_text():
    html = R["render"]({"title": "t", "sections": [{"heading": "h", "bars": [["<a>", 50], ["b", 100]], "table": [["k"], ["<x>"]]}]})
    assert "width:50.0%" in html and "width:100.0%" in html and "<a>" not in html and "&lt;x&gt;" in html
    with pytest.raises(ValueError):
        R["bars"]([["a", -1]])

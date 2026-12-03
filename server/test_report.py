import pathlib
import runpy

import pytest

R = runpy.run_path(str(pathlib.Path(__file__).parent.parent / ".claude/skills/sap-analysis/report.py"))


def test_report_scales_bars_and_escapes_sap_text():
    html = R["render"]({"title": "t", "sections": [{"heading": "h", "data": [["<a>", 50], ["b", 100]], "table": [["k"], ["<x>"]]}]})
    assert "width:50.0%" in html and "width:100.0%" in html and "<a>" not in html and "&lt;x&gt;" in html
    with pytest.raises(ValueError):
        R["chart"]("bar", [["a", -1]])


def test_report_chart_types():
    rows = [["<Jan>", 1], ["Feb", 3]]
    for kind in ("bar", "column", "line", "pie"):
        out = R["chart"](kind, rows)
        assert "&lt;Jan&gt;" in out and "<Jan>" not in out
    assert "75.0%" in R["chart"]("pie", rows)
    for kind, bad in (("pie", [["a", 0]]), ("radar", rows), ("line", [["a", float("nan")]])):
        with pytest.raises(ValueError):
            R["chart"](kind, bad)

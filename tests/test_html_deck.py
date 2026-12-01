"""A deck must be one file that works with no network.

That is a hard constraint, not a preference: the point of a single-file deck is
that it survives being emailed, put on a USB stick, or opened on a machine with
no internet.
"""

import re

import pytest

from mi import report
from mi.plugin import load as load_plugin
from mi import manifest
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "screening"


@pytest.fixture()
def project():
    return manifest.load(EXAMPLE)


@pytest.fixture()
def plugin():
    return load_plugin("her")


def rows():
    return [
        {"record": "screen/model-a/Ni_111/H", "label": "Ni_111", "value": -0.283,
         "unit": "eV", "sd": 0.01, "params": {"at_frac": {"Ni": 1.0}}},
        {"record": "screen/model-a/NiFe25_111/H", "label": "NiFe25_111", "value": -0.462,
         "unit": "eV", "sd": None, "params": {"at_frac": {"Ni": 0.75, "Fe": 0.25}}},
        {"record": "screen/model-a/Pt_111/H", "label": "Pt_111", "value": -0.086,
         "unit": "eV", "sd": None, "params": {"at_frac": {"Pt": 1.0}}},
    ]


def test_deck_is_self_contained(project, plugin):
    html = report.make_html_deck(project, plugin, "HER", "dG_H", rows())
    # no external requests of any kind
    assert not re.search(r'src="https?://', html)
    assert not re.search(r'href="https?://', html)
    assert "<script" not in html.lower()
    assert "plotly" not in html.lower()
    assert "@import" not in html


def test_deck_contains_the_numbers(project, plugin):
    html = report.make_html_deck(project, plugin, "HER", "dG_H", rows())
    assert "NiFe25_111" in html
    assert "-0.462" in html


def test_deck_has_the_expected_sections(project, plugin):
    html = report.make_html_deck(project, plugin, "HER", "dG_H", rows())
    for heading in ("概要", "分布", "上位", "限界"):
        assert heading in html, heading


def test_deck_includes_an_inline_svg(project, plugin):
    html = report.make_html_deck(project, plugin, "HER", "dG_H", rows())
    assert "<svg" in html and "</svg>" in html
    assert "<circle" in html


def test_deck_escapes_untrusted_text(project, plugin):
    data = [dict(rows()[0], label="<script>alert(1)</script>")]
    html = report.make_html_deck(project, plugin, "<b>x</b>", "dG_H", data)
    assert "<script>alert" not in html
    assert "&lt;script&gt;" in html


def test_deck_with_citations(project, plugin):
    html = report.make_html_deck(project, plugin, "HER", "dG_H", rows(),
                                 citations=["Sakai 2026 — A paper doi:10.1/x"])
    assert "参考文献" in html
    assert "Sakai 2026" in html


def test_deck_without_rows_is_still_valid(project, plugin):
    html = report.make_html_deck(project, plugin, "HER", "dG_H", [])
    assert "<!doctype html>" in html
    assert "記録がありません" in html or "プロットできる値がありません" in html


def test_deck_is_printable(project, plugin):
    html = report.make_html_deck(project, plugin, "HER", "dG_H", rows())
    assert "@media print" in html
    assert "scroll-snap" in html


def test_cli_writes_html(tmp_path, capsys):
    import shutil
    from mi import cli, manifest as m, registry

    root = tmp_path / "her"
    shutil.copytree(EXAMPLE, root)
    project = m.load(root)
    db = registry.connect(root / ".mi" / "index.sqlite")
    registry.collect(root, project.result_dir, db)
    db.close()

    out = tmp_path / "deck.html"
    rc = cli.main(["-C", str(root), "report", "--metric", "dG_H", "--html", str(out)])
    assert rc == 0
    assert out.is_file()
    text = out.read_text()
    assert "<!doctype html>" in text and "dG_H" in text

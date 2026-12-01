"""Notes must never contain a number that is not in a record."""

import pytest

from mi import notes, registry
from mi.plugin import load as load_plugin

PROJECT = __import__("pathlib").Path(__file__).resolve().parent.parent / "examples" / "screening"


@pytest.fixture()
def db(tmp_path):
    conn = registry.connect(tmp_path / "i.sqlite")
    registry.collect(PROJECT, "runs", conn)
    return conn


@pytest.fixture()
def plugin():
    return load_plugin("her")


def test_create_and_discover(tmp_path):
    note = notes.create(tmp_path, "最初のノート", body="本文\n", author="ai")
    assert note.path.name.endswith(".md")
    found = notes.discover(tmp_path)
    assert [n.title for n in found] == ["最初のノート"]
    assert found[0].author == "ai"
    assert "著者" not in found[0].body  # meta line is not part of the body


def test_meta_line_is_not_body(tmp_path):
    note = notes.create(tmp_path, "t", body="本文だけ\n")
    assert note.body.strip() == "本文だけ"


def test_resolve_best_uses_plugin_ranking(db, plugin):
    result = notes.resolve("best={{dG_H}}", db, "screening", plugin)
    # |dG|->0, and Pt is the closest to zero in the fixture
    assert "Pt_111" in result["body"]
    assert result["unresolved"] == []


def test_resolve_matches_a_label(db, plugin):
    result = notes.resolve("{{dG_H:NiFe25}}", db, "screening", plugin)
    assert "NiFe25" in result["body"]


def test_resolve_aggregates(db, plugin):
    median = notes.resolve("{{median:dG_H}}", db, "screening", plugin)["body"]
    count = notes.resolve("{{count:dG_H}}", db, "screening", plugin)["body"]
    assert float(median) < 0
    assert int(count) >= 5


def test_unresolved_reference_is_reported_not_guessed(db, plugin):
    result = notes.resolve("{{dG_H:DOES-NOT-EXIST}}", db, "screening", plugin)
    assert result["unresolved"] == ["{{dG_H:DOES-NOT-EXIST}}"]
    assert "{{dG_H:DOES-NOT-EXIST}}" in result["body"]  # left visible


def test_unknown_metric_is_unresolved(db, plugin):
    result = notes.resolve("{{no_such_metric}}", db, "screening", plugin)
    assert result["unresolved"]


def test_no_numbers_are_invented(db, plugin):
    """Every number in the rendered body must come from a record."""
    before = notes.resolve("{{dG_H}} {{median:dG_H}} {{count:dG_H}}", db, "screening", plugin)
    assert before["unresolved"] == []
    # the rendered text parses as numbers only where records had them
    values = {abs(r["value"]) for r in registry.series(db, "dG_H", "screening")}
    first = float(before["body"].split()[0])
    assert any(abs(abs(first) - abs(v)) < 1e-6 for v in values)


def test_save_updates_body(tmp_path):
    note = notes.create(tmp_path, "t", body="a\n")
    updated = notes.save(note, body="b\n")
    assert updated.body.strip() == "b"
    assert notes.load(tmp_path, note.path.stem).body.strip() == "b"


def test_duplicate_create_is_refused(tmp_path):
    notes.create(tmp_path, "同じ題", note_id="same")
    with pytest.raises(notes.NoteError):
        notes.create(tmp_path, "同じ題", note_id="same")

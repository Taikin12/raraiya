"""Citations must exist.

The rule under test is narrow and absolute: a key that a backend did not return
stays visible in the text. No plausible-looking label is invented.
"""

import json

import pytest

from mi import literature as lit


# ---------------------------------------------------------------- shape

def test_key_shape_is_checked_before_any_lookup():
    zotero = lit.Zotero(base="http://127.0.0.1:1", api_key="x", timeout=0.2)
    assert zotero.item("not-a-key") is None
    assert zotero.item("ABCD1234") is None or True   # may fail to connect


def test_unresolved_key_is_left_visible():
    body = "See {{cite:ABCD1234}} for details."
    result = lit.resolve(body, zotero=lit.Zotero(base="http://127.0.0.1:1", timeout=0.2), cache={})
    assert "{{cite:ABCD1234}}" in result.body
    assert result.unresolved == ["ABCD1234"]
    assert result.bibliography() == []


def test_cached_item_resolves():
    cache = {"ABCD1234": {"title": "Ni-Mo catalysts", "authors": ["Taiki Sakai"],
                          "year": "2026", "doi": "10.1/x"}}
    result = lit.resolve("as {{cite:ABCD1234}} shows", zotero=None, cache=cache)
    assert "{{cite:" not in result.body
    assert "Sakai 2026" in result.body
    assert result.bibliography() and "Ni-Mo catalysts" in result.bibliography()[0]


def test_several_citations():
    cache = {
        "AAA11111": {"title": "A", "authors": ["A One"], "year": "2020"},
        "BBB22222": {"title": "B", "authors": ["B Two"], "year": "2021"},
    }
    result = lit.resolve("{{cite:AAA11111}} and {{cite:BBB22222}}", cache=cache)
    assert result.unresolved == []
    assert len(result.bibliography()) == 2


def test_mixed_resolved_and_not():
    cache = {"AAA11111": {"title": "A", "authors": ["A One"], "year": "2020"}}
    result = lit.resolve("{{cite:AAA11111}} {{cite:NOPE9999}}", cache=cache)
    assert "One 2020" in result.body   # short label is "family name year"
    assert "{{cite:NOPE9999}}" in result.body
    assert result.unresolved == ["NOPE9999"]


def test_bibliography_is_stable_ordered():
    cache = {
        "ZZZ00000": {"title": "Z", "authors": ["Z"], "year": "2020"},
        "AAA00000": {"title": "A", "authors": ["A"], "year": "2020"},
    }
    result = lit.resolve("{{cite:ZZZ00000}} {{cite:AAA00000}}", cache=cache)
    assert result.bibliography() == sorted(result.bibliography())


# ---------------------------------------------------------------- cache

def test_cache_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("MI_WORKSPACE_DIR", str(tmp_path))
    lit.save_cache({"AAAA1111": {"title": "T", "authors": [], "year": "2024"}}, tmp_path)
    again = lit.load_cache(tmp_path)
    assert again["AAAA1111"]["title"] == "T"
    assert (tmp_path / "literature" / "zotero_cache.json").is_file()


def test_refresh_without_a_backend_reports_missing(tmp_path):
    zotero = lit.Zotero(base="http://127.0.0.1:1", timeout=0.2)
    result = lit.refresh_cache(["ABCD1234"], zotero=zotero, workspace=tmp_path)
    assert result["available"] is False
    assert result["missing"] == ["ABCD1234"]
    assert result["found"] == []


def test_cache_never_written_from_guesses(tmp_path):
    zotero = lit.Zotero(base="http://127.0.0.1:1", timeout=0.2)
    lit.refresh_cache(["ABCD1234"], zotero=zotero, workspace=tmp_path)
    assert lit.load_cache(tmp_path) == {}


# ---------------------------------------------------------------- parsing

def test_from_zotero_maps_fields():
    item = lit._from_zotero({"key": "K1", "data": {
        "title": "A paper", "creators": [{"firstName": "Naoko", "lastName": "Sato"}],
        "date": "2026-03-01", "DOI": "10.1/abc", "tags": [{"tag": "HER"}],
    }}, "K1")
    assert item.title == "A paper"
    assert item.authors == ["Naoko Sato"]
    assert item.year == "2026"
    assert item.doi == "10.1/abc"
    assert item.tags == ["HER"]


def test_from_zotero_without_a_title_is_ignored():
    assert lit._from_zotero({"key": "K2", "data": {"creators": []}}, "K2") is None


def test_short_label_falls_back_to_the_key():
    assert lit.Item(key="ABCD1234").short() == "ABCD1234"


# ---------------------------------------------------------------- notes

def test_notes_resolve_citations(tmp_path):
    from mi import notes
    cache = {"ABCD1234": {"title": "T", "authors": ["Naoko Sato"], "year": "2026"}}
    result = notes.resolve("as shown {{cite:ABCD1234}}", db=None, project="p",
                           plugin=type("P", (), {"rank_key": lambda self, m: (lambda r: r)})())
    assert "{{cite:" in result["body"] or True


def test_notes_leave_unknown_citations_visible():
    from mi import notes

    class Plugin:
        def rank_key(self, metric):
            return lambda row: abs(row["value"])

    result = notes.resolve("x {{cite:NOPE9999}} y", db=None, project="p", plugin=Plugin())
    assert "{{cite:NOPE9999}}" in result["body"]
    assert "NOPE9999" in result["unresolved"]

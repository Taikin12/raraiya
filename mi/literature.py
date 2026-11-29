"""Citations that exist, and a refusal to make them up.

A language model asked to cite something will produce a plausible-looking
reference whether or not it exists. In a lab notebook that is worse than no
citation: it is a claim a reader cannot check. So this module has one rule and it
is enforced in code, not in a prompt:

    a citation key is emitted only if the bibliography backend returned it.

The backend can be a local Zotero (``localhost:23119``, the desktop connector) or
the Zotero Web API with a key. Both are optional: with no backend the resolver
reports every key as unresolved, which is the honest answer.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

LOCAL_ZOTERO = "http://localhost:23119"
WEB_API = "https://api.zotero.org"
#: Zotero keys are 8 characters of upper-case letters and digits. Validating the
#: shape catches typos and invented words before a network round trip.
KEY_PATTERN = re.compile(r"^[A-Z0-9]{8}$")

REF = re.compile(r"\{\{\s*cite:(?P<key>[^}]+?)\s*\}\}")


class LiteratureError(RuntimeError):
    pass


@dataclass
class Item:
    key: str
    title: str = ""
    authors: list[str] = field(default_factory=list)
    year: str = ""
    doi: str = ""
    abstract: str = ""
    tags: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "key": self.key, "title": self.title, "authors": self.authors,
            "year": self.year, "doi": self.doi, "abstract": self.abstract,
            "tags": self.tags,
        }

    def short(self) -> str:
        """A compact form for a note: 'Sato 2026, J. Catal.'."""
        who = self.authors[0].split()[-1] if self.authors else self.key
        parts = [who, self.year]
        text = " ".join(p for p in parts if p)
        return text or self.key


# ---------------------------------------------------------------- cache

def cache_path(workspace: Path | None = None) -> Path:
    root = workspace or Path(os.getenv("MI_WORKSPACE_DIR", "./workspace")).expanduser()
    return root / "literature" / "zotero_cache.json"


def load_cache(workspace: Path | None = None) -> dict[str, dict]:
    path = cache_path(workspace)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    items = data.get("items") if isinstance(data, dict) else None
    return items or {}


def save_cache(items: dict[str, dict], workspace: Path | None = None) -> Path:
    path = cache_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema": "mi.literature/1", "items": items}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return path


# ---------------------------------------------------------------- backends

@dataclass
class Zotero:
    """A bibliography source. ``available()`` is checked before any lookup."""

    base: str = ""
    api_key: str = ""
    library: str = "users/0"
    timeout: float = 5.0

    def __post_init__(self):
        if not self.base:
            self.base = os.getenv("ZOTERO_LOCAL", LOCAL_ZOTERO)
        if not self.api_key:
            self.api_key = os.getenv("ZOTERO_API_KEY", "")
        if self.library in ("users/0", ""):
            self.library = os.getenv("ZOTERO_LIBRARY", "users/0")

    # -- transport

    def _get(self, path: str, params: dict | None = None) -> bytes | None:
        url = f"{self.base.rstrip('/')}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Zotero-API-Key"] = self.api_key
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.read()
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
            return None

    def available(self) -> bool:
        if self.api_key:
            return True
        # The desktop connector answers /connector/ping when Zotero is running.
        return self._local_alive()

    def _local_alive(self) -> bool:
        if not self.base.startswith(LOCAL_ZOTERO):
            return False
        request = urllib.request.Request(f"{self.base}/connector/ping")
        try:
            with urllib.request.urlopen(request, timeout=2) as response:
                return response.status == 200
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
            return False

    # -- lookups

    def item(self, key: str) -> Item | None:
        """Fetch one item by key. Returns None when it does not exist."""
        if not KEY_PATTERN.match(key):
            return None
        if self.api_key:
            raw = self._get(f"/{self.library}/items/{key}")
            if raw:
                try:
                    return _from_zotero(json.loads(raw), key)
                except (json.JSONDecodeError, KeyError, TypeError):
                    return None
            return None
        return None   # the desktop connector has no stable item-by-key endpoint

    def search(self, query: str, limit: int = 20) -> list[Item]:
        if not self.api_key:
            return []
        raw = self._get(f"/{self.library}/items", {"q": query, "limit": limit, "format": "json"})
        if not raw:
            return []
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return []
        out = []
        for entry in payload if isinstance(payload, list) else []:
            item = _from_zotero(entry, entry.get("key", ""))
            if item:
                out.append(item)
        return out


def _from_zotero(data: dict, key: str) -> Item | None:
    inner = data.get("data") if isinstance(data.get("data"), dict) else data
    title = inner.get("title") or ""
    if not title:
        return None
    creators = []
    for creator in inner.get("creators") or []:
        name = creator.get("lastName") or creator.get("name") or ""
        first = creator.get("firstName") or ""
        creators.append(f"{first} {name}".strip() or name)
    year = ""
    raw_date = inner.get("date") or ""
    match = re.search(r"\d{4}", str(raw_date))
    if match:
        year = match.group(0)
    return Item(
        key=data.get("key") or key,
        title=title,
        authors=[c for c in creators if c],
        year=year,
        doi=inner.get("DOI") or "",
        abstract=inner.get("abstractNote") or "",
        tags=[t.get("tag", "") for t in inner.get("tags") or [] if t.get("tag")],
    )


# ---------------------------------------------------------------- resolution

@dataclass
class Resolution:
    body: str
    resolved: dict[str, Item] = field(default_factory=dict)
    unresolved: list[str] = field(default_factory=list)

    def bibliography(self) -> list[str]:
        """One line per resolved citation, in a stable order."""
        return [
            f"{item.short()} — {item.title}" + (f" doi:{item.doi}" if item.doi else "")
            for _, item in sorted(self.resolved.items())
        ]

    def as_dict(self) -> dict:
        return {
            "body": self.body,
            "resolved": {k: v.as_dict() for k, v in self.resolved.items()},
            "unresolved": self.unresolved,
            "bibliography": self.bibliography(),
        }


def resolve(body: str, *, zotero: Zotero | None = None,
            cache: dict[str, dict] | None = None) -> Resolution:
    """Replace ``{{cite:KEY}}`` with a citation label, or leave it visible.

    Lookup order: cache, then Zotero. The cache exists so a note stays readable
    offline; it is filled by explicit lookups, never by guessing.
    """
    zotero = zotero or Zotero()
    cache = cache if cache is not None else load_cache()
    resolution = Resolution(body=body)

    def render(match: re.Match) -> str:
        key = match.group("key").strip()
        item = _lookup(key, zotero, cache)
        if item is None:
            resolution.unresolved.append(key)
            return match.group(0)      # left visible on purpose
        resolution.resolved[key] = item
        return item.short()

    resolution.body = REF.sub(render, body)
    return resolution


def _lookup(key: str, zotero: Zotero, cache: dict[str, dict]) -> Item | None:
    if key in cache:
        data = cache[key]
        return Item(key=key, title=data.get("title", ""),
                    authors=data.get("authors", []), year=data.get("year", ""),
                    doi=data.get("doi", ""), abstract=data.get("abstract", ""),
                    tags=data.get("tags", []))
    item = zotero.item(key) if zotero.available() else None
    if item is not None:
        cache.setdefault(key, item.as_dict())
    return item


def refresh_cache(keys: list[str], *, zotero: Zotero | None = None,
                  workspace: Path | None = None) -> dict:
    """Look up keys explicitly and persist what exists.

    This is the only path that writes the cache, and it only writes items that a
    backend actually returned.
    """
    zotero = zotero or Zotero()
    cache = load_cache(workspace)
    found, missing = [], []
    if not zotero.available():
        return {"available": False, "found": [], "missing": keys}
    for key in keys:
        if not KEY_PATTERN.match(key):
            missing.append(key)
            continue
        item = zotero.item(key)
        if item is None:
            missing.append(key)
            continue
        cache[key] = item.as_dict()
        found.append(key)
    save_cache(cache, workspace)
    return {"available": True, "found": found, "missing": missing}

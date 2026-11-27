"""Who did it.

Attribution, not authentication. The question this answers is "whose run is
this?" — a record with no actor is a number with no owner, and in a shared lab
that is the difference between "we measured this" and "someone measured
something".

Where the name comes from, in order:

1. an explicit ``actor`` (CLI flag, API body) — for scripts
2. ``X-Raraiya-Actor`` — what the server sets after resolving a request
3. reverse-proxy identity headers — Cloudflare Access, Authentik, or any
   ``X-Auth-Request-*`` proxy; this is the normal case in deployment
4. ``MI_ACTOR`` / the OS user — a local run by a human at a terminal

If none of these is available the actor is ``unknown``. That is deliberate:
inventing a name would be worse than admitting there is none.
"""

from __future__ import annotations

import getpass
import os
from dataclasses import dataclass

UNKNOWN = "unknown"

#: headers a proxy may use to say who the user is, most specific first.
#: Cloudflare Access does not document these as stable API, so they are treated
#: as hints, not guarantees.
PROXY_HEADERS = (
    "Cf-Access-Authenticated-User-Email",
    "X-Auth-Request-Email",
    "X-Auth-Request-User",
    "X-Forwarded-Email",
    "X-Forwarded-User",
    "X-User-Email",
)


@dataclass(frozen=True)
class Actor:
    name: str
    source: str = "unknown"  # explicit | header | env | os | unknown

    def as_dict(self) -> dict:
        return {"name": self.name, "source": self.source}

    @property
    def known(self) -> bool:
        return self.name != UNKNOWN


def from_headers(headers) -> Actor | None:
    """Resolve from request headers (a ``dict`` or an email.message-like map)."""
    for header in PROXY_HEADERS:
        try:
            value = headers.get(header)
        except (AttributeError, TypeError):
            value = None
        if value:
            return Actor(_clean(value), "header")
    return None


def from_environment() -> Actor | None:
    explicit = os.getenv("MI_ACTOR", "").strip()
    if explicit:
        return Actor(_clean(explicit), "env")
    try:
        user = getpass.getuser()
    except (OSError, KeyError):
        user = ""
    if user:
        return Actor(_clean(user), "os")
    return None


def resolve(headers=None, explicit: str = "") -> Actor:
    if explicit and explicit.strip():
        return Actor(_clean(explicit), "explicit")
    if headers is not None:
        found = from_headers(headers)
        if found:
            return found
    return from_environment() or Actor(UNKNOWN)


def _clean(value: str) -> str:
    """Normalise a name: first address of a list, lowercase, no control chars."""
    text = str(value).split(",")[0].strip()
    text = "".join(ch for ch in text if ch.isprintable())
    return text.lower() if "@" in text else text

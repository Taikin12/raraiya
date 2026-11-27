"""Attribution: whose number is this?

These tests are about *not* inventing an identity. "unknown" is a valid and
honest answer; a plausible-looking wrong name is not.
"""

import pytest

from mi import identity


def test_explicit_wins():
    actor = identity.resolve(headers={"Cf-Access-Authenticated-User-Email": "a@x.jp"}, explicit="taikin")
    assert actor.name == "taikin" and actor.source == "explicit"


def test_cloudflare_header():
    actor = identity.resolve(headers={"Cf-Access-Authenticated-User-Email": "Naoko@Example.jp"})
    assert actor.name == "naoko@example.jp"  # emails are normalised to lowercase
    assert actor.source == "header"


def test_authentik_headers():
    for header in ("X-Auth-Request-Email", "X-Auth-Request-User", "X-Forwarded-User"):
        actor = identity.resolve(headers={header: "sato"})
        assert actor.name == "sato", header


def test_header_list_takes_the_first_address():
    actor = identity.resolve(headers={"X-Forwarded-User": "a@x, b@x"})
    assert actor.name == "a@x"


def test_header_ignores_control_characters():
    actor = identity.resolve(headers={"X-User-Email": "bad\x00name\x1b"})
    assert "\x00" not in actor.name and "\x1b" not in actor.name


def test_environment_fallback(monkeypatch):
    monkeypatch.setenv("MI_ACTOR", "from-env")
    actor = identity.resolve()
    assert actor.name == "from-env" and actor.source == "env"


def test_os_user_fallback(monkeypatch):
    monkeypatch.delenv("MI_ACTOR", raising=False)
    actor = identity.resolve()
    assert actor.source in ("os", "unknown")
    if actor.source == "os":
        assert actor.name


def test_unknown_is_explicit(monkeypatch):
    monkeypatch.delenv("MI_ACTOR", raising=False)
    monkeypatch.setattr(identity.getpass, "getuser", lambda: (_ for _ in ()).throw(OSError()))
    actor = identity.resolve()
    assert actor.name == identity.UNKNOWN
    assert not actor.known


def test_empty_headers_do_not_win(monkeypatch):
    monkeypatch.setenv("MI_ACTOR", "env-user")
    actor = identity.resolve(headers={"Cf-Access-Authenticated-User-Email": ""})
    assert actor.name == "env-user"


def test_as_dict_is_serialisable():
    payload = identity.resolve(explicit="x").as_dict()
    assert payload == {"name": "x", "source": "explicit"}

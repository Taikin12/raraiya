"""Tests for mi/agentconfig.py — the embedded agent's model configuration.

Every test redirects MI_CONFIG_DIR and PI_CODING_AGENT_DIR so the real
~/.mi-harness and ~/.pi/agent are never touched.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from mi import agentconfig as ac
from mi import nodes as nodes_mod


@pytest.fixture(autouse=True)
def _isolate_config(tmp_path, monkeypatch):
    """Redirect every path the module touches away from the user's home."""
    cfg = tmp_path / "cfg"
    pi = tmp_path / "pi"
    cfg.mkdir()
    pi.mkdir()
    # CONFIG_DIR is a module-level Path in nodes.py, evaluated at import time,
    # so monkeypatching the env var alone is not enough — patch the attribute.
    monkeypatch.setattr(nodes_mod, "CONFIG_DIR", cfg)
    monkeypatch.setattr(ac, "CONFIG_DIR", cfg)
    monkeypatch.setenv("MI_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(pi))
    monkeypatch.delenv("RARAIYA_AGENT_KEY", raising=False)
    yield {"cfg": cfg, "pi": pi}


# ---------------------------------------------------------------- 1. empty state


def test_load_on_fresh_dir_gives_kind_none_and_not_ready():
    cfg = ac.load()
    assert cfg.kind == "none"
    pub = cfg.public()
    assert pub["ready"] is False
    assert pub["has_key"] is False


def test_status_on_empty_reports_probe_error_as_misset():
    st = ac.status()
    assert st["ok"] is True
    assert st["probe"]["ok"] is False
    assert st["probe"]["error"] == "未設定"


# ---------------------------------------------------------------- 2. local config


def test_local_config_writes_models_json_with_raraiya_local_provider(_isolate_config):
    cfg = ac.AgentConfig(
        kind="local",
        model="qwen3-coder",
        base_url="http://127.0.0.1:11434/v1",
        api="openai-completions",
    )
    ac.save(cfg)
    models_path = ac.models_json_path()
    assert models_path.is_file()
    data = json.loads(models_path.read_text())
    assert "raraiya-local" in data["providers"]
    assert len(data["providers"]) == 1
    entry = data["providers"]["raraiya-local"]
    assert entry["baseUrl"] == "http://127.0.0.1:11434/v1"
    assert entry["api"] == "openai-completions"
    assert entry["apiKey"] == "$RARAIYA_AGENT_KEY"
    model_ids = [m["id"] for m in entry["models"]]
    assert "qwen3-coder" in model_ids
    # write_text does not set mode; agentconfig does not chmod models.json.
    # (Noted explicitly: no mode assertion here.)


# ---------------------------------------------------------------- 3. cloud config


def test_cloud_config_uses_provider_name_and_builtin_api():
    cfg = ac.AgentConfig(
        kind="cloud",
        provider="openai",
        model="gpt-5",
        api="openai-responses",
    )
    ac.save(cfg)
    data = json.loads(ac.models_json_path().read_text())
    assert "openai" in data["providers"]
    entry = data["providers"]["openai"]
    assert entry["api"] == "openai-responses"
    # Built-in providers: Pi knows the URL, so no baseUrl is written.
    assert "baseUrl" not in entry


# ---------------------------------------------------------------- 4. key never reaches disk in models.json / agent.json / settings.json


def test_key_never_appears_in_models_or_agent_or_settings_json(_isolate_config):
    canary = "sk-CANARY-9f3a2b1c"
    ac.set_key(canary)
    cfg = ac.AgentConfig(kind="cloud", provider="openai", model="gpt-5", api="openai-responses")
    ac.save(cfg)
    ac.apply_to_pi()

    models_text = ac.models_json_path().read_text()
    settings_text = (Path(os.environ["PI_CODING_AGENT_DIR"]) / "settings.json").read_text()
    agent_text = ac.path().read_text()

    assert canary not in models_text
    assert canary not in settings_text
    assert canary not in agent_text
    assert ac.read_key() == canary


# ---------------------------------------------------------------- 5. key file mode is 0600


def test_key_file_mode_is_0600(_isolate_config):
    ac.set_key("sk-test-mode", "openai")
    key_path = ac.key_path("openai")
    assert key_path.is_file()
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600


# ---------------------------------------------------------------- 6. agent_env


def test_agent_env_contains_key_when_set(_isolate_config):
    ac.set_key("sk-env-test")
    ac.save(ac.AgentConfig(kind="cloud", provider="openai", model="gpt-5", api="openai-responses"))
    env = ac.agent_env()
    assert env["RARAIYA_AGENT_KEY"] == "sk-env-test"
    # Parent env is inherited: PATH must survive.
    assert "PATH" in env


def test_agent_env_does_not_invent_key_when_unset():
    env = ac.agent_env(base={"PATH": "/usr/bin"})
    assert "RARAIYA_AGENT_KEY" not in env


def test_agent_env_propagates_to_built_in_provider_var():
    ac.set_key("sk-env-openai")
    ac.save(ac.AgentConfig(kind="cloud", provider="openai", model="gpt-5", api="openai-responses"))
    env = ac.agent_env(base={"PATH": "/usr/bin"})
    # OpenAI's built-in env var is also populated from the same key.
    assert env["OPENAI_API_KEY"] == "sk-env-openai"


# ---------------------------------------------------------------- 7. apply_to_pi merges rather than replaces


def test_apply_to_pi_preserves_unrelated_settings_and_is_idempotent(_isolate_config):
    pi_dir = Path(os.environ["PI_CODING_AGENT_DIR"])
    settings = pi_dir / "settings.json"
    settings.write_text(json.dumps({"theme": "dark", "defaultModel": "old"}))

    ac.save(ac.AgentConfig(kind="cloud", provider="openai", model="gpt-5", api="openai-responses"))
    changed_first = ac.apply_to_pi()

    data = json.loads(settings.read_text())
    assert data["theme"] == "dark"
    assert data["defaultModel"] == "gpt-5"
    assert data["defaultProvider"] == "openai"
    assert "defaultModel" in changed_first
    assert "defaultProvider" in changed_first

    # Second call with the same config: nothing changes.
    changed_second = ac.apply_to_pi()
    assert changed_second == []


# ---------------------------------------------------------------- 8. apply_to_pi with a corrupt settings.json


def test_apply_to_pi_on_corrupt_settings_discards_and_replaces(_isolate_config):
    """The implementation catches JSONDecodeError and falls back to {}.

    This means a corrupt settings.json is silently discarded rather than
    preserved or flagged. The test documents the ACTUAL behaviour.
    """
    pi_dir = Path(os.environ["PI_CODING_AGENT_DIR"])
    settings = pi_dir / "settings.json"
    settings.write_text("{not valid json")

    ac.save(ac.AgentConfig(kind="cloud", provider="openai", model="gpt-5", api="openai-responses"))
    changed = ac.apply_to_pi()

    # The corrupt content is gone; fresh data was written.
    data = json.loads(settings.read_text())
    assert data["defaultModel"] == "gpt-5"
    assert "defaultProvider" in changed


# ---------------------------------------------------------------- 9. write_models_json preserves foreign providers?


def test_write_models_json_refuses_to_overwrite_unmarked_file(_isolate_config):
    """The docstring says the file is 'regenerated on every save', but the
    implementation checks for a ``__raraiya`` marker. If an existing
    models.json lacks that marker, write_models_json returns None and leaves
    the file untouched — so foreign providers survive.

    This is the ACTUAL behaviour; the docstring is slightly misleading.
    """
    models_path = ac.models_json_path()
    foreign = {"providers": {"mine": {"baseUrl": "x", "api": "openai-completions"}}}
    models_path.write_text(json.dumps(foreign))

    cfg = ac.AgentConfig(kind="local", model="m", base_url="http://x/v1")
    result = ac.write_models_json(cfg)

    # The function refused to overwrite: returned None, file unchanged.
    assert result is None
    data = json.loads(models_path.read_text())
    assert "mine" in data["providers"]
    assert "__raraiya" not in data


def test_write_models_json_overwrites_when_marker_is_present():
    """Once we own the file (marker present), subsequent saves replace it."""
    models_path = ac.models_json_path()
    owned = {"__raraiya": True, "providers": {"old": {}}}
    models_path.write_text(json.dumps(owned))

    cfg = ac.AgentConfig(kind="local", model="m", base_url="http://x/v1")
    result = ac.write_models_json(cfg)

    assert result is not None
    data = json.loads(models_path.read_text())
    assert "raraiya-local" in data["providers"]
    assert "old" not in data["providers"]


# ---------------------------------------------------------------- 10. probe never raises


def test_probe_does_not_raise_when_curl_is_missing(_isolate_config, monkeypatch):
    ac.save(ac.AgentConfig(kind="local", model="m", base_url="http://127.0.0.1:9999/v1"))
    # Pretend curl does not exist on PATH.
    monkeypatch.setattr(ac.shutil, "which", lambda _: None)
    result = ac.probe()
    assert result["ok"] is True  # "curl がないため未確認"
    assert "note" in result


def test_probe_does_not_raise_when_subprocess_fails(_isolate_config, monkeypatch):
    ac.save(ac.AgentConfig(kind="local", model="m", base_url="http://127.0.0.1:9999/v1"))

    def fake_run(*args, **kwargs):
        raise FileNotFoundError("curl not found")

    monkeypatch.setattr(ac.subprocess, "run", fake_run)
    result = ac.probe()
    assert result["ok"] is False
    assert "error" in result


def test_probe_returns_failure_on_nonzero_curl_exit(_isolate_config, monkeypatch):
    ac.save(ac.AgentConfig(kind="local", model="m", base_url="http://127.0.0.1:9999/v1"))

    class FakeResult:
        returncode = 7
        stdout = ""
        stderr = "connection refused"

    monkeypatch.setattr(ac.subprocess, "run", lambda *a, **kw: FakeResult())
    result = ac.probe()
    assert result["ok"] is False
    assert "connection refused" in result["error"]


def test_probe_on_cloud_returns_ok_with_note():
    ac.save(ac.AgentConfig(kind="cloud", provider="openai", model="gpt-5", api="openai-responses"))
    result = ac.probe()
    assert result["ok"] is True
    assert "note" in result


# ---------------------------------------------------------------- 11. clear_key


def test_clear_key_removes_file_and_read_key_returns_empty(_isolate_config):
    ac.set_key("sk-to-clear", "openai")
    assert ac.read_key("openai") == "sk-to-clear"
    ac.clear_key("openai")
    assert ac.read_key("openai") == ""
    assert not ac.key_path("openai").exists()
    # Calling clear_key again when already absent is a no-op.
    ac.clear_key()
    assert ac.read_key() == ""


# ---------------------------------------------------------------- 12. CLI round-trip


def _cli(argv):
    from mi import cli
    return cli.main(argv)


def test_cli_agent_providers_returns_zero(capsys):
    assert _cli(["agent", "providers"]) == 0
    out = capsys.readouterr().out
    assert "openai" in out


def test_cli_agent_local_creates_models_json(_isolate_config, capsys):
    assert _cli(["agent", "local", "--model", "m", "--base-url", "http://x/v1"]) == 0
    assert ac.models_json_path().is_file()


def test_cli_agent_show_does_not_leak_key(_isolate_config, capsys):
    ac.set_key("sk-SECRET-cli-test")
    ac.save(ac.AgentConfig(kind="cloud", provider="openai", model="gpt-5", api="openai-responses"))
    assert _cli(["agent", "show"]) == 0
    out = capsys.readouterr().out
    assert "sk-SECRET-cli-test" not in out
    assert "あり" in out  # key presence is noted, but not the value


def test_cli_agent_apply_returns_zero(_isolate_config):
    ac.save(ac.AgentConfig(kind="cloud", provider="openai", model="gpt-5", api="openai-responses"))
    assert _cli(["agent", "apply"]) == 0


def test_cli_agent_clear_resets_to_none(_isolate_config, capsys):
    ac.set_key("sk-will-clear")
    ac.save(ac.AgentConfig(kind="cloud", provider="openai", model="gpt-5", api="openai-responses"))
    assert _cli(["agent", "clear"]) == 0
    cfg = ac.load()
    assert cfg.kind == "none"
    assert ac.read_key() == ""


# ---------------------------------------------------------------- 13. CLI prompt order (regression: used to fail with "unrecognized arguments")


def test_cli_agent_cloud_with_json_at_end(_isolate_config, capsys):
    """``mi agent cloud --provider openai --model gpt-5 --json`` used to fail
    because --json was only on the top-level parser. The main() hoist fixes it.
    """
    rc = _cli(["agent", "cloud", "--provider", "openai", "--model", "gpt-5", "--json"])
    assert rc == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    assert data["ok"] is True
    assert data["config"]["provider"] == "openai"
    assert data["config"]["model"] == "gpt-5"


# --------------------------------------------------- applied / honest status

def test_foreign_models_json_is_reported_not_silently_ignored():
    """A models.json we did not write is left alone — but say so.

    The file is deliberately not overwritten (it may be hand-written), which
    means the configured model never reaches Pi. Before this check, `agent show`
    printed 準備完了: はい in exactly that state, sending the user to look at the
    model rather than at the file.
    """
    from mi import agentconfig as ac

    pi_dir = Path(os.environ["PI_CODING_AGENT_DIR"])
    pi_dir.mkdir(parents=True, exist_ok=True)
    (pi_dir / "models.json").write_text(
        json.dumps({"providers": {"mine": {"baseUrl": "http://x/v1",
                                           "api": "openai-completions"}}})
    )

    cfg = ac.AgentConfig(kind="local", model="m", base_url="http://a/v1",
                         api="openai-completions")
    ac.save(cfg)

    state = ac.load().public()["applied"]
    assert state["ok"] is False
    assert state.get("foreign") is True
    assert "変更していません" in state["reason"]

    # and the file really was left untouched
    data = json.loads((pi_dir / "models.json").read_text())
    assert list(data["providers"]) == ["mine"]


def test_applied_is_true_when_the_provider_landed():
    from mi import agentconfig as ac

    ac.save(ac.AgentConfig(kind="local", model="m", base_url="http://a/v1",
                           api="openai-completions"))
    state = ac.load().public()["applied"]
    assert state["ok"] is True
    assert state["provider"] == "raraiya-local"


def test_ready_and_applied_disagree_only_when_pi_cannot_see_it():
    from mi import agentconfig as ac

    pi_dir = Path(os.environ["PI_CODING_AGENT_DIR"])
    pi_dir.mkdir(parents=True, exist_ok=True)
    (pi_dir / "models.json").write_text('{"providers": {}}')
    ac.save(ac.AgentConfig(kind="local", model="m", base_url="http://a/v1"))
    public = ac.load().public()
    assert public["ready"] is True      # our config is complete
    assert public["applied"]["ok"] is False   # but Pi will not load it


# ------------------------------------------------- custom (arbitrary URL) endpoint

def test_custom_provider_needs_a_url():
    """An unknown provider id without baseUrl would be ignored by Pi.

    Pi only adds a provider it does not ship when the entry carries baseUrl and
    api; writing it anyway produces a models.json that looks configured and does
    nothing. The CLI refuses instead.
    """
    from mi import cli

    rc = cli.main(["agent", "cloud", "--provider", "my-gateway", "--model", "m"])
    assert rc == 2
    assert not ac.load().model or ac.load().provider != "my-gateway"


def test_custom_provider_with_url_is_written_like_any_other():
    from mi import cli

    rc = cli.main(["agent", "cloud", "--provider", "my-gateway",
                   "--base-url", "https://gw.example.com/v1",
                   "--api", "anthropic-messages", "--model", "claude-x"])
    assert rc == 0
    cfg = ac.load()
    assert (cfg.kind, cfg.provider, cfg.base_url, cfg.api) == (
        "cloud", "my-gateway", "https://gw.example.com/v1", "anthropic-messages")

    data = json.loads(ac.models_json_path().read_text())
    entry = data["providers"]["my-gateway"]
    assert entry["baseUrl"] == "https://gw.example.com/v1"
    assert entry["api"] == "anthropic-messages"
    assert entry["apiKey"] == "$RARAIYA_AGENT_KEY"
    assert [m["id"] for m in entry["models"]] == ["claude-x"]


# ------------------------------------------- connect first, choose a model later

def test_a_provider_can_be_saved_before_you_know_the_model():
    """The natural order is connect -> list models -> pick.

    Requiring the model up front made the first step impossible: you cannot ask
    an endpoint what it serves until it is saved, and you could not save it
    until you had already answered.
    """
    from mi import agentconfig as ac

    cfg = ac.AgentConfig(kind="local", base_url="http://127.0.0.1:11434/v1", model="")
    ac.save(cfg)                      # must not raise
    assert ac.load().model == ""

    data = json.loads(ac.models_json_path().read_text())
    entry = data["providers"]["raraiya-local"]
    assert entry["models"] == []       # legal: the list can be filled later
    assert ac.load().public()["ready"] is False   # but it is not ready yet


def test_describe_says_the_model_is_missing_rather_than_showing_a_slash():
    from mi import agentconfig as ac

    assert ac.AgentConfig(kind="cloud", provider="openai").describe() == "openai（モデル未選択）"
    assert ac.AgentConfig(kind="local", base_url="http://x/v1").describe() == "http://x/v1（モデル未選択）"


def test_apply_does_not_claim_a_default_model_it_does_not_have():
    """Writing defaultModel "" would make Pi start on nothing and look broken."""
    from mi import agentconfig as ac

    ac.save(ac.AgentConfig(kind="local", base_url="http://x/v1", model=""))
    ac.apply_to_pi()
    settings = json.loads((Path(os.environ["PI_CODING_AGENT_DIR"]) / "settings.json").read_text())
    assert settings.get("defaultProvider") == "raraiya-local"
    assert "defaultModel" not in settings


def test_probe_models_returns_what_the_endpoint_serves(monkeypatch):
    from mi import agentconfig as ac

    ac.save(ac.AgentConfig(kind="local", base_url="http://127.0.0.1:9/v1", model=""))
    seen = {}

    class _P:
        returncode = 0
        stdout = '{"data":[{"id":"a"},{"id":"b"}]}\n200'
        stderr = ""

    def fake(args, **kw):
        seen["args"] = args
        return _P()

    monkeypatch.setattr(ac.subprocess, "run", fake)
    got = ac.probe(models=True)
    assert got["ok"] is True
    assert got["models"] == ["a", "b"]
    assert any("127.0.0.1:9/v1/models" in a for a in seen["args"])


def test_probe_models_reports_a_401_as_a_result(monkeypatch):
    from mi import agentconfig as ac

    ac.save(ac.AgentConfig(kind="local", base_url="http://127.0.0.1:9/v1", model=""))

    class _P:
        returncode = 22
        stdout = "401"
        stderr = "curl: (22) The requested URL returned error: 401"

    monkeypatch.setattr(ac.subprocess, "run", lambda *a, **k: _P())
    got = ac.probe(models=True)
    assert got["ok"] is False
    assert got["http"] == "401"


# ------------------------------------------------------- several stored keys

def test_two_providers_keep_separate_keys():
    """Trying a second provider must not destroy the first credential.

    The single agent.key meant `mi agent key` for a new provider silently
    overwrote the old one, so switching back cost you the key each time.
    """
    ac.set_key("sk-deepseek-1111", "deepseek")
    ac.set_key("sk-openai-2222", "openai")

    ac.save(ac.AgentConfig(kind="cloud", provider="deepseek", model="deepseek-chat"))
    assert ac.read_key() == "sk-deepseek-1111"

    ac.save(ac.AgentConfig(kind="cloud", provider="openai", model="gpt-5"))
    assert ac.read_key() == "sk-openai-2222"
    # and the other is still there
    assert ac.read_key("deepseek") == "sk-deepseek-1111"


def test_list_keys_shows_hints_and_never_the_key():
    ac.set_key("sk-aaaa-bbbb-cccc", "openai")
    ac.set_key("sk-dddd-eeee-ffff", "deepseek")
    ac.save(ac.AgentConfig(kind="cloud", provider="openai", model="gpt-5"))

    rows = ac.list_keys()
    by_id = {r["id"]: r for r in rows}
    assert set(by_id) == {"openai", "deepseek"}
    assert by_id["openai"]["in_use"] is True
    assert by_id["deepseek"]["in_use"] is False
    dump = json.dumps(rows)
    assert "sk-aaaa-bbbb-cccc" not in dump and "sk-dddd-eeee-ffff" not in dump


def test_key_entered_before_the_provider_is_adopted_on_save():
    """`mi agent key` then `mi agent cloud ...` must end up connected.

    This is the exact order a new user follows, and the key used to stay parked
    in a placeholder while the provider reported "no key".
    """
    ac.set_key("sk-early-1234")
    assert ac.read_key() == "sk-early-1234"       # visible before a provider exists

    ac.save(ac.AgentConfig(kind="cloud", provider="openai", model="gpt-5"))
    assert ac.load().has_key() is True
    assert ac.read_key("openai") == "sk-early-1234"
    assert ac.agent_env()["RARAIYA_AGENT_KEY"] == "sk-early-1234"


def test_a_real_key_beats_an_adopted_one():
    ac.set_key("sk-for-openai", "openai")
    ac.set_key("sk-parked")                        # no provider yet -> parked
    ac.save(ac.AgentConfig(kind="cloud", provider="openai", model="gpt-5"))
    assert ac.read_key("openai") == "sk-for-openai"


def test_switching_provider_keeps_each_key_with_cli():
    from mi import cli

    ac.set_key("sk-1111", "deepseek")
    ac.set_key("sk-2222", "openai")
    ac.save(ac.AgentConfig(kind="cloud", provider="openai", model="gpt-5"))
    assert cli.main(["agent", "use-key", "--name", "deepseek"]) == 0
    assert ac.load().provider == "deepseek"
    assert ac.read_key() == "sk-1111"
    assert ac.read_key("openai") == "sk-2222"


def test_use_key_refuses_a_provider_that_has_no_stored_key():
    from mi import cli

    ac.save(ac.AgentConfig(kind="cloud", provider="openai", model="gpt-5"))
    assert cli.main(["agent", "use-key", "--name", "gemini"]) == 1

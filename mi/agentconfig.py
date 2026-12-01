"""Which model the embedded agent should use, and how to reach it.

Where this lives and what it writes
-----------------------------------
The user-level agent directory (``~/.pi/agent``, or ``PI_CODING_AGENT_DIR``)
belongs to Pi, not to us: Pi manages ``auth.json`` and ``models-store.json``
itself, and writing those by hand risks a format we do not control. Raraiya
therefore keeps its own record in ``$MI_CONFIG_DIR/agent.json`` and *derives*
Pi's ``models.json`` from it. The derived file is regenerated on every save, so
it is always a function of ``agent.json`` and never edited by hand.

The key never goes into ``models.json``. That file is read by Pi at request time
and is the sort of thing people paste into an issue. Instead the key is written
to a mode-0600 file beside it and passed to the agent process as an environment
variable, which is what Pi's ``"$NAME"`` interpolation expects.

Two shapes, deliberately
------------------------
* a **cloud provider** — a built-in Pi provider (``openai``, ``anthropic``,
  ``openrouter``, …) plus an API key. Pi already knows these endpoints and model
  lists; we only supply the credential and the default model.
* a **local endpoint** — any OpenAI-compatible server (Ollama, vLLM, LM Studio,
  llama.cpp). These need ``baseUrl`` and ``api``, both of which ``agent.json``
  carries, and the key is a dummy value the server ignores.

The distinction is one field (``kind``), not two code paths everywhere: both end
up as a provider entry in ``models.json``.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .nodes import CONFIG_DIR

AGENT_FILE = "agent.json"
KEY_ENV = "RARAIYA_AGENT_KEY"
KEY_FILE = "agent.key"

#: Built-in Pi providers worth offering by name. Not exhaustive on purpose:
#: ``provider`` accepts anything, these are the ones with a documented key var.
CLOUD_PROVIDERS: dict[str, dict[str, str]] = {
    "openai": {"label": "OpenAI", "env": "OPENAI_API_KEY", "api": "openai-responses"},
    "anthropic": {"label": "Anthropic", "env": "ANTHROPIC_API_KEY", "api": "anthropic-messages"},
    "openrouter": {"label": "OpenRouter", "env": "OPENROUTER_API_KEY", "api": "openai-completions"},
    "google": {"label": "Google", "env": "GEMINI_API_KEY", "api": "google-generative-ai"},
    "deepseek": {"label": "DeepSeek", "env": "DEEPSEEK_API_KEY", "api": "openai-completions"},
    "groq": {"label": "Groq", "env": "GROQ_API_KEY", "api": "openai-completions"},
    "mistral": {"label": "Mistral", "env": "MISTRAL_API_KEY", "api": "openai-completions"},
}

#: What a local server normally looks like, so the form can prefill it.
LOCAL_PRESETS: dict[str, dict[str, str]] = {
    "ollama": {"label": "Ollama", "baseUrl": "http://127.0.0.1:11434/v1"},
    "vllm": {"label": "vLLM", "baseUrl": "http://127.0.0.1:8000/v1"},
    "lmstudio": {"label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1"},
    "llamacpp": {"label": "llama.cpp", "baseUrl": "http://127.0.0.1:8080/v1"},
}


class AgentConfigError(ValueError):
    pass


@dataclass
class AgentConfig:
    """The agent's model choice. ``kind`` is "cloud" or "local"."""

    kind: str = "none"
    provider: str = ""
    model: str = ""
    base_url: str = ""
    #: "openai-completions" | "openai-responses" | "anthropic-messages" | ...
    api: str = "openai-completions"
    #: Pi settings.json ``defaultProvider`` / ``defaultModel`` mirror.
    thinking: str = ""
    extra_models: list[str] = field(default_factory=list)

    def key_file(self) -> Path:
        return CONFIG_DIR / KEY_FILE

    def has_key(self) -> bool:
        return self.key_file().is_file() and self.key_file().stat().st_size > 0

    def public(self) -> dict:
        """What the UI may see: never the key itself."""
        data = asdict(self)
        data["has_key"] = self.has_key()
        data["key_env"] = KEY_ENV
        data["ready"] = self.kind != "none" and bool(self.model) and (
            self.kind == "local" or data["has_key"]
        )
        # "ready" used to mean only "our own config is complete", which reads
        # as "the agent will work". It does not: Pi reads models.json, and
        # write_models_json() refuses to touch a file it does not own. Say so
        # rather than let the user wonder why a configured model never appears.
        data["models_json"] = str(models_json_path())
        data["applied"] = models_json_state(self)
        data["describe"] = self.describe()
        return data

    def describe(self) -> str:
        if self.kind == "none":
            return "未設定"
        if self.kind == "local":
            return f"{self.model} @ {self.base_url}"
        return f"{self.provider}/{self.model}"


def path() -> Path:
    return CONFIG_DIR / AGENT_FILE


def load() -> AgentConfig:
    file = path()
    if not file.is_file():
        return AgentConfig()
    try:
        data = json.loads(file.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise AgentConfigError(f"{file}: {exc}") from exc
    known = {f for f in AgentConfig.__dataclass_fields__}
    return AgentConfig(**{k: v for k, v in data.items() if k in known})


def save(config: AgentConfig) -> AgentConfig:
    validate(config)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    file = path()
    tmp = file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(asdict(config), ensure_ascii=False, indent=2) + "\n")
    tmp.replace(file)
    write_models_json(config)
    return config


def validate(config: AgentConfig) -> None:
    if config.kind not in ("none", "cloud", "local"):
        raise AgentConfigError(f"unknown kind {config.kind!r}")
    if config.kind == "none":
        return
    if not config.model:
        raise AgentConfigError("model is required")
    if config.kind == "local":
        if not config.base_url:
            raise AgentConfigError("a local endpoint needs a base_url")
        if not config.base_url.startswith(("http://", "https://")):
            raise AgentConfigError("base_url must start with http:// or https://")
    if config.kind == "cloud" and not config.provider:
        raise AgentConfigError("a cloud provider needs a provider name")


def set_key(secret: str) -> Path:
    """Store the key 0600 next to the config. Never inside models.json."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    target = CONFIG_DIR / KEY_FILE
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(secret.strip() + "\n")
    os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
    return target


def clear_key() -> None:
    target = CONFIG_DIR / KEY_FILE
    try:
        target.unlink()
    except FileNotFoundError:
        pass


def read_key() -> str:
    try:
        return (CONFIG_DIR / KEY_FILE).read_text().strip()
    except OSError:
        return ""


def models_json_path() -> Path:
    """Pi's models.json, in whichever agent directory is in effect."""
    base = Path(os.getenv("PI_CODING_AGENT_DIR", "~/.pi/agent")).expanduser()
    return base / "models.json"


def provider_entry(config: AgentConfig) -> dict:
    """The single provider block that describes this configuration."""
    if config.kind == "local":
        return {
            "name": "Raraiya local endpoint",
            "baseUrl": config.base_url,
            "api": config.api or "openai-completions",
            "apiKey": f"${KEY_ENV}",
            "models": [{"id": config.model, "name": config.model}]
            + [{"id": m, "name": m} for m in config.extra_models if m and m != config.model],
        }
    provider = config.provider
    entry: dict = {"apiKey": f"${KEY_ENV}"}
    if config.api:
        entry["api"] = config.api
    if config.base_url:
        entry["baseUrl"] = config.base_url
    entry["models"] = [{"id": config.model, "name": config.model}] + [
        {"id": m, "name": m} for m in config.extra_models if m and m != config.model
    ]
    entry["name"] = CLOUD_PROVIDERS.get(provider, {}).get("label", provider)
    return entry


def models_json_state(config: AgentConfig) -> dict:
    """Whether Pi will actually load what we think we configured.

    ``ok`` is true only when our provider entry is present in models.json.
    ``foreign`` reports the case that matters: a models.json we did not write
    (no marker), which we deliberately leave alone, so the configured model is
    invisible to Pi until the user moves that file aside.
    """
    target = models_json_path()
    if config.kind == "none":
        return {"ok": False, "path": str(target), "reason": "未設定"}
    try:
        data = json.loads(target.read_text()) if target.is_file() else {}
    except (OSError, json.JSONDecodeError):
        data = {}
    provider_id = config.provider if config.kind == "cloud" else "raraiya-local"
    providers = data.get("providers") if isinstance(data, dict) else None
    if isinstance(providers, dict) and provider_id in providers:
        return {"ok": True, "path": str(target), "provider": provider_id}
    if target.is_file() and not (isinstance(data, dict) and data.get("__raraiya")):
        return {
            "ok": False,
            "path": str(target),
            "foreign": True,
            "reason": f"{target} は Raraiya が書いたものではないため変更していません"
                      "（手書きの設定を消さないため）。このモデルを使うには、"
                      "ファイルを退避するか __raraiya マーカーを付けてください。",
        }
    return {"ok": False, "path": str(target), "reason": "models.json が未生成"}


def write_models_json(config: AgentConfig) -> Path | None:
    """Regenerate Pi's models.json from our config.

    The file is owned by us: a marker key records that, and if the file exists
    without the marker we refuse to overwrite it rather than discard a
    hand-written configuration the user may have added themselves.
    """
    target = models_json_path()
    if config.kind == "none":
        return None
    existing: dict = {}
    if target.is_file():
        try:
            existing = json.loads(target.read_text())
        except (OSError, json.JSONDecodeError):
            existing = {}
        if existing and not existing.get("__raraiya"):
            return None
    provider_id = config.provider if config.kind == "cloud" else "raraiya-local"
    data = {
        "$schema": "https://pi.dev/schemas/models.schema.json",
        "__raraiya": True,
        "providers": {provider_id: provider_entry(config)},
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return target


def agent_env(base: dict | None = None) -> dict:
    """Environment for the agent child: the key, and Pi's default model."""
    env = dict(os.environ if base is None else base)
    try:
        config = load()
    except AgentConfigError:
        return env
    key = read_key()
    if key:
        env[KEY_ENV] = key
        # Built-in providers look for their own variable; the derived
        # models.json points at ours, and this covers the built-in path too.
        name = CLOUD_PROVIDERS.get(config.provider, {}).get("env")
        if config.kind == "cloud" and name:
            env.setdefault(name, key)
    return env


def settings_overrides() -> dict:
    """Keys to merge into Pi's settings.json so it starts on this model."""
    try:
        config = load()
    except AgentConfigError:
        return {}
    if config.kind == "none" or not config.model:
        return {}
    provider = config.provider if config.kind == "cloud" else "raraiya-local"
    out = {"defaultProvider": provider, "defaultModel": config.model}
    return out


def apply_to_pi() -> list[str]:
    """Merge our defaults into Pi's settings.json. Returns what changed."""
    target = Path(os.getenv("PI_CODING_AGENT_DIR", "~/.pi/agent")).expanduser() / "settings.json"
    want = settings_overrides()
    if not want:
        return []
    data: dict = {}
    if target.is_file():
        try:
            data = json.loads(target.read_text())
        except (OSError, json.JSONDecodeError):
            data = {}
    changed = []
    for key, value in want.items():
        if data.get(key) != value:
            data[key] = value
            changed.append(key)
    if changed:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return changed


def probe(env: dict | None = None) -> dict:
    """Is the local endpoint reachable? Never raises, never blocks for long."""
    try:
        config = load()
    except AgentConfigError as exc:
        return {"ok": False, "error": str(exc)}
    if config.kind == "none":
        return {"ok": False, "error": "未設定"}
    if config.kind == "cloud":
        return {"ok": True, "note": "クラウド（到達性は問い合わせ時に判定）"}
    if shutil.which("curl") is None:
        return {"ok": True, "note": "curl がないため未確認"}
    url = config.base_url.rstrip("/") + "/models"
    try:
        proc = subprocess.run(
            ["curl", "-fsS", "--max-time", "3", "-o", "/dev/null", "-w", "%{http_code}", url],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": str(exc)}
    code = (proc.stdout or "").strip()
    if proc.returncode == 0 and code.startswith("2"):
        return {"ok": True, "http": code}
    return {"ok": False, "http": code or None, "error": (proc.stderr or "").strip()[:200]}


def status() -> dict:
    try:
        config = load()
    except AgentConfigError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "config": config.public(), "probe": probe()}

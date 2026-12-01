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
        where = self.base_url if self.kind == "local" else self.provider
        if not self.model:
            return f"{where}（モデル未選択）"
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
    """Check the parts that must be consistent; allow an incomplete setup.

    A model id is NOT required. The natural order of work is "connect to the
    provider, then find out what models it serves, then pick one" — and the
    first step used to be impossible, because saving a provider with no model
    failed validation. ``ready`` reports whether the setup is complete; the
    file is allowed to hold a half-finished one.
    """
    if config.kind not in ("none", "cloud", "local"):
        raise AgentConfigError(f"unknown kind {config.kind!r}")
    if config.kind == "none":
        return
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


def _model_list(config: AgentConfig) -> list[dict]:
    """Every model this provider should expose.

    Empty is allowed: a provider can be saved before you know what it serves,
    and Pi only needs the list by the time you actually run something.
    """
    ids = [config.model] if config.model else []
    ids += [m for m in config.extra_models if m and m not in ids]
    return [{"id": m, "name": m} for m in ids]


def provider_entry(config: AgentConfig) -> dict:
    """The single provider block that describes this configuration."""
    if config.kind == "local":
        return {
            "name": "Raraiya local endpoint",
            "baseUrl": config.base_url,
            "api": config.api or "openai-completions",
            "apiKey": f"${KEY_ENV}",
            "models": _model_list(config),
        }
    provider = config.provider
    entry: dict = {"apiKey": f"${KEY_ENV}"}
    if config.api:
        entry["api"] = config.api
    if config.base_url:
        entry["baseUrl"] = config.base_url
    entry["models"] = _model_list(config)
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
    """Keys to merge into Pi's settings.json so it starts on this provider.

    Only ``defaultModel`` is conditional. A provider can be chosen before its
    models are known, and writing ``defaultModel: ""`` would make Pi start on
    nothing and look broken; leaving the key out lets Pi ask.
    """
    try:
        config = load()
    except AgentConfigError:
        return {}
    if config.kind == "none":
        return {}
    provider = config.provider if config.kind == "cloud" else "raraiya-local"
    out = {"defaultProvider": provider}
    if config.model:
        out["defaultModel"] = config.model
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


def _key_header(config: AgentConfig) -> list[str]:
    """Authorization for a probe, from the stored key. Never printed."""
    if not config.has_key():
        return []
    secret = read_key().strip()
    if not secret:
        return []
    return ["-H", f"Authorization: Bearer {secret}"]


def probe(env: dict | None = None, *, models: bool = False) -> dict:
    """Is the endpoint reachable, and what does it serve?

    The model list matters more than the status code: the natural order is
    "connect, then choose a model", and without a list the only way to fill
    that field is to already know the answer.

    Never raises; a 401 is a result, not an exception.
    """
    try:
        config = load()
    except AgentConfigError as exc:
        return {"ok": False, "error": str(exc)}
    if config.kind == "none":
        return {"ok": False, "error": "未設定"}
    # A cloud provider with no URL is reached through Pi's own knowledge of it;
    # we cannot ask it anything without calling out with the user's key, which
    # is the agent's job at request time, not ours here.
    if config.kind == "cloud" and not config.base_url:
        return {"ok": True, "note": "クラウド（到達性は問い合わせ時に判定）",
                "models": _model_list(config) and [m["id"] for m in _model_list(config)]}
    if not config.base_url:
        return {"ok": False, "error": "URL がありません"}
    if shutil.which("curl") is None:
        return {"ok": True, "note": "curl がないため未確認"}
    url = config.base_url.rstrip("/") + "/models"
    args = ["curl", "-fsS", "--max-time", "4", "-w", "\n%{http_code}", *(_key_header(config) if models else []), url]
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=6)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": str(exc)}
    body = proc.stdout or ""
    code = body.strip().splitlines()[-1] if body.strip() else ""
    ok = proc.returncode == 0 and code.startswith("2")
    out: dict = {"ok": ok, "http": code or None}
    if not ok:
        out["error"] = (proc.stderr or "").strip()[:200]
    if models:
        listed: list[str] = []
        try:
            payload = json.loads(body.rsplit(code, 1)[0]) if ok else {}
            items = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(items, list):
                listed = [str(i.get("id")) for i in items if isinstance(i, dict) and i.get("id")]
        except (ValueError, TypeError):
            pass
        if not listed:
            # Anthropic-style endpoints answer /v1/models with {"data": [...]}
            # too; an empty list here means it does not implement the route at
            # all, which is common and not an error worth surfacing.
            listed = [m["id"] for m in _model_list(config)]
        out["models"] = listed[:200]
    return out


def status() -> dict:
    try:
        config = load()
    except AgentConfigError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "config": config.public(), "probe": probe()}

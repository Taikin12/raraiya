"""Three notifications, and no more.

A notifier that reports everything is a notifier nobody reads. This one exists
for the three moments where a quiet notification saves a day: a run is waiting
for approval, something went wrong or hit a budget, and a cycle finished.

Configuration lives in ``~/.mi-harness/notifications.json``:

```json
{
  "webhooks": [
    {"url": "https://discord.com/api/webhooks/...", "kind": "discord"},
    {"url": "https://hooks.slack.com/...", "kind": "slack"},
    {"url": "https://example.com/hook", "kind": "generic"}
  ],
  "min_interval_seconds": 30
}
```

No config means no notifications and no error: a missing file is a working
configuration, same as compute_nodes.json.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_DIR = Path(os.getenv("MI_CONFIG_DIR", "~/.mi-harness")).expanduser()
CONFIG_FILE = "notifications.json"

#: The only events worth waking someone for.
APPROVAL = "approval.waiting"
ALERT = "alert"
CYCLE = "cycle.completed"
KINDS = (APPROVAL, ALERT, CYCLE)

TITLES = {
    APPROVAL: "承認待ち",
    ALERT: "異常 / 予算上限",
    CYCLE: "サイクル完了",
}


class NotifyError(RuntimeError):
    pass


@dataclass
class Target:
    url: str
    kind: str = "generic"       # generic | slack | discord
    events: tuple[str, ...] = KINDS

    def as_dict(self) -> dict:
        return {"url": self.url, "kind": self.kind, "events": list(self.events)}


@dataclass
class Notifier:
    targets: list[Target] = field(default_factory=list)
    min_interval: float = 30.0
    timeout: float = 5.0
    #: last send time per (url, event), so a flapping job cannot spam
    _last: dict[tuple[str, str], float] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # -------------------------------------------------- config

    @classmethod
    def from_config(cls, path: Path | None = None) -> "Notifier":
        path = path or (CONFIG_DIR / CONFIG_FILE)
        if not path.is_file():
            return cls()
        try:
            data = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            raise NotifyError(f"{path}: {exc}") from exc

        targets = []
        for entry in data.get("webhooks") or []:
            url = str(entry.get("url") or "").strip()
            if not url:
                continue
            events = tuple(entry.get("events") or KINDS)
            targets.append(Target(url=url, kind=str(entry.get("kind", "generic")),
                                  events=tuple(e for e in events if e in KINDS)))
        return cls(targets=targets,
                   min_interval=float(data.get("min_interval_seconds", 30) or 0))

    @property
    def enabled(self) -> bool:
        return bool(self.targets)

    # -------------------------------------------------- sending

    def notify(self, kind: str, *, title: str = "", text: str = "",
               fields: dict | None = None, dry_run: bool = False) -> dict:
        """Send one notification. Returns a summary; never raises on delivery.

        A failing webhook must not take down the thing it is reporting about, so
        errors are collected into the result rather than raised.
        """
        if kind not in KINDS:
            raise NotifyError(f"unknown notification kind {kind!r}; expected one of {KINDS}")
        payload_fields = dict(fields or {})
        title = title or TITLES[kind]
        sent, skipped, failed = [], [], []

        for target in self.targets:
            if kind not in target.events:
                skipped.append({"url": target.url, "reason": "not subscribed"})
                continue
            if self._throttled(target.url, kind):
                skipped.append({"url": target.url, "reason": "throttled"})
                continue
            if dry_run:
                sent.append({"url": target.url, "dry_run": True})
                continue
            try:
                _post(target, kind, title, text, payload_fields, self.timeout)
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
                failed.append({"url": target.url, "error": str(exc)})
                continue
            sent.append({"url": target.url})
            self._mark(target.url, kind)
        return {"kind": kind, "sent": sent, "skipped": skipped, "failed": failed}

    def _throttled(self, url: str, kind: str) -> bool:
        if self.min_interval <= 0:
            return False
        with self._lock:
            last = self._last.get((url, kind), 0.0)
            return time.time() - last < self.min_interval

    def _mark(self, url: str, kind: str) -> None:
        with self._lock:
            self._last[(url, kind)] = time.time()


def _body(kind: str, title: str, text: str, fields: dict) -> str:
    lines = [f"**{title}**", ""]
    if text:
        lines.append(text)
    for key, value in fields.items():
        lines.append(f"- {key}: {value}")
    return "\n".join(lines)


def _post(target: Target, kind: str, title: str, text: str,
          fields: dict, timeout: float) -> None:
    if target.kind == "slack":
        body = {"text": _body(kind, title, text, fields)}
    elif target.kind == "discord":
        body = {"content": _body(kind, title, text, fields)}
    else:
        body = {"kind": kind, "title": title, "text": text, "fields": fields}

    request = urllib.request.Request(
        target.url,
        data=json.dumps(body, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if response.status >= 400:
            raise NotifyError(f"{target.url}: HTTP {response.status}")


# ---------------------------------------------------------------- wiring

#: Which bus event means which notification. Deliberately tiny: this map is the
#: contract, and anything not in it is not worth a push notification.
BUS_MAP = {
    "policy.blocked": APPROVAL,
    "job.anomaly": ALERT,
    "records.collected": CYCLE,
}


def listen(bus, notifier: Notifier | None = None, *, stop: threading.Event | None = None) -> None:
    """Follow the event bus and forward the three kinds.

    Runs in its own thread; the caller keeps a reference only to stop it.
    """
    notifier = notifier or Notifier.from_config()
    if not notifier.enabled:
        return
    with bus.subscribe() as sub:
        while not (stop and stop.is_set()):
            try:
                event = next(sub)
            except StopIteration:
                break
            kind = BUS_MAP.get(event.kind)
            if kind is None:
                continue
            payload = event.payload or {}
            try:
                notifier.notify(
                    kind,
                    title=TITLES[kind],
                    text=f"{event.kind}: {payload.get('id') or payload.get('stage') or ''}",
                    fields={k: v for k, v in payload.items()
                            if isinstance(v, (str, int, float, bool))},
                )
            except NotifyError:
                continue

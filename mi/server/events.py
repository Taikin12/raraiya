"""A publish/subscribe bus for state changes.

The viewer and an agent both need to know when something happened: a record was
collected, a job finished, a proposal changed. Polling works but makes latency a
function of the poll interval and turns every client into a small load source.

Events are deliberately dumb: a monotonic id, a kind, and a payload. Anything
that can subscribe (SSE, a test, a future webhook) sees the same stream, and a
client that reconnects with ``last_id`` gets exactly what it missed.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from dataclasses import dataclass, field


@dataclass
class Event:
    id: int
    kind: str
    payload: dict = field(default_factory=dict)
    at: float = field(default_factory=time.time)

    def as_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "payload": self.payload, "at": self.at}

    def sse(self) -> str:
        return f"id: {self.id}\ndata: {json.dumps(self.as_dict(), ensure_ascii=False)}\n\n"


class Bus:
    """In-process event bus with replay.

    ``history`` is bounded on purpose: this is a UI feed, not the audit trail.
    The audit trail is ``runs/**/result.json`` and ``execs/**/exec.json`` on
    disk, which are durable and survive a restart.
    """

    def __init__(self, history: int = 500):
        self._lock = threading.Lock()
        self._next = 1
        self._subscribers: list[queue.Queue[Event | None]] = []
        self._history: list[Event] = []
        self._history_limit = history

    def publish(self, kind: str, **payload) -> Event:
        with self._lock:
            event = Event(id=self._next, kind=kind, payload=payload)
            self._next += 1
            self._history.append(event)
            if len(self._history) > self._history_limit:
                self._history = self._history[-self._history_limit:]
            subscribers = list(self._subscribers)
        for sub in subscribers:
            try:
                sub.put_nowait(event)
            except queue.Full:  # a stalled client must not block a run
                pass
        return event

    def subscribe(self, last_id: int = 0, maxsize: int = 200) -> "Subscription":
        channel: queue.Queue[Event | None] = queue.Queue(maxsize=maxsize)
        with self._lock:
            backlog = [e for e in self._history if e.id > last_id]
            self._subscribers.append(channel)
        for event in backlog:
            try:
                channel.put_nowait(event)
            except queue.Full:
                break
        return Subscription(self, channel)

    def _remove(self, channel) -> None:
        with self._lock:
            if channel in self._subscribers:
                self._subscribers.remove(channel)

    @property
    def last_id(self) -> int:
        with self._lock:
            return self._next - 1


class Subscription:
    def __init__(self, bus: Bus, channel: queue.Queue):
        self._bus = bus
        self._channel = channel

    def __iter__(self):
        return self

    def __next__(self) -> Event:
        try:
            event = self._channel.get(timeout=30)
        except queue.Empty:
            raise StopIteration from None
        if event is None:  # closed
            raise StopIteration from None
        return event

    def get(self, timeout: float | None = None) -> Event | None:
        """Block for up to ``timeout`` seconds; return None on timeout or close.

        Unlike ``__next__`` this does not raise StopIteration on timeout, so
        callers (the SSE heartbeat loop) can distinguish "no event yet" from
        "the subscription is closed".
        """
        try:
            event = self._channel.get(timeout=timeout)
        except queue.Empty:
            return None
        if event is None:  # closed
            return None
        return event

    def close(self) -> None:
        self._bus._remove(self._channel)
        try:
            self._channel.put_nowait(None)
        except queue.Full:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

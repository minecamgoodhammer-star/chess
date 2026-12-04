"""Server-Sent-Events hub.

Each browser tab gets a Channel. Two kinds of traffic go through it:

* discrete events (engine list changes, errors, toasts)  -> FIFO queue
* the live analysis stream                                -> a single "latest"
  builder slot. The builder is called lazily when the SSE thread is ready to
  send, so a fast engine can never build up a backlog: the browser always gets
  the engine's *current* opinion, never a queue of stale ones.
"""
from __future__ import annotations

import collections
import json
import logging
import threading
import time
from typing import Callable, Optional

log = logging.getLogger("hub")

MIN_ANALYSIS_INTERVAL = 0.06  # seconds between analysis frames (~16 fps max)


class Channel:
    def __init__(self, client_id: str):
        self.client_id = client_id
        self.cv = threading.Condition()
        self.events: collections.deque = collections.deque(maxlen=500)
        self.latest: Optional[Callable[[], dict]] = None
        self.closed = False

    def push(self, event: dict) -> None:
        with self.cv:
            self.events.append(event)
            self.cv.notify_all()

    def set_latest(self, builder: Callable[[], dict]) -> None:
        with self.cv:
            self.latest = builder
            self.cv.notify_all()

    def clear_latest(self) -> None:
        with self.cv:
            self.latest = None

    def take(self, timeout: float):
        with self.cv:
            if not self.events and self.latest is None and not self.closed:
                self.cv.wait(timeout)
            events = list(self.events)
            self.events.clear()
            builder, self.latest = self.latest, None
            return events, builder

    def close(self) -> None:
        with self.cv:
            self.closed = True
            self.cv.notify_all()


class Hub:
    def __init__(self, on_disconnect: Optional[Callable[[str], None]] = None):
        self.lock = threading.Lock()
        self.channels: dict[str, Channel] = {}
        self.on_disconnect = on_disconnect

    def open(self, client_id: str) -> Channel:
        ch = Channel(client_id)
        with self.lock:
            old = self.channels.get(client_id)
            self.channels[client_id] = ch
        if old:
            old.close()
        return ch

    def release(self, ch: Channel) -> None:
        ch.close()
        with self.lock:
            current = self.channels.get(ch.client_id) is ch
            if current:
                del self.channels[ch.client_id]
        if current and self.on_disconnect:
            try:
                self.on_disconnect(ch.client_id)
            except Exception:  # pragma: no cover
                log.exception("disconnect handler failed")

    def _get(self, client_id: str) -> Optional[Channel]:
        with self.lock:
            return self.channels.get(client_id)

    def push(self, client_id: str, event: dict) -> None:
        ch = self._get(client_id)
        if ch:
            ch.push(event)

    def set_latest(self, client_id: str, builder: Callable[[], dict]) -> None:
        ch = self._get(client_id)
        if ch:
            ch.set_latest(builder)

    def clear_latest(self, client_id: str) -> None:
        ch = self._get(client_id)
        if ch:
            ch.clear_latest()

    def broadcast(self, event: dict) -> None:
        with self.lock:
            chans = list(self.channels.values())
        for ch in chans:
            ch.push(event)

    def client_count(self) -> int:
        with self.lock:
            return len(self.channels)


def sse_format(event: dict) -> str:
    return "data: " + json.dumps(event, separators=(",", ":")) + "\n\n"


def sse_stream(hub: Hub, client_id: str, hello: Callable[[], dict]):
    """Generator used as the body of the /api/stream response."""
    ch = hub.open(client_id)
    try:
        yield "retry: 1500\n\n"
        yield sse_format(hello())
        while not ch.closed:
            events, builder = ch.take(timeout=12)
            if not events and builder is None:
                yield ": keepalive\n\n"
                continue
            for ev in events:
                yield sse_format(ev)
            if builder is not None:
                try:
                    frame = builder()
                except Exception:  # pragma: no cover
                    log.exception("analysis snapshot failed")
                    frame = None
                if frame:
                    yield sse_format(frame)
                    time.sleep(MIN_ANALYSIS_INTERVAL)
    finally:
        hub.release(ch)

"""Provider interruptions of a live channel, reported as one notification (LIVE-15).

The provider sometimes ends a channel's stream and answers its URL with a server
error for a minute or so, typically at a programme boundary **[observed 2026-12-05
and 12-06: Sky Sports F1 right before qualifying and after the race]**. The relay
then logs several warnings across two connections: reconnect attempts, "all sources
exhausted" on the connection that was cut, and "tune failed" when Plex's recorder
comes back too early. Each became its own push notification, none of which said
whether the recording survived.

This tracker turns that into one message per interruption, sent when the outcome
is known:

- the channel played again within ``settle_s``: "dropped for N s", low priority;
- it did not: "still down" (higher priority if a reconnect was refused), and a
  short follow-up when it plays again within ``follow_up_s``.

Messages name the channel and the kind of error, never the panel's host or URL.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

log = logging.getLogger("pitlane.relay")

Send = Callable[[str, str, int, list[str]], None]

_CODE = re.compile(r"(?:Server returned|HTTP)\s+(\d)(?:XX|\d\d)\b", re.IGNORECASE)
_FFMPEG_PREFIX = re.compile(r"^\[[^\]]*\]\s*")
_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.IGNORECASE)


def describe(error: str | None) -> str:
    """What went wrong, in a few words and without hosts or URLs."""
    if not error:
        return "the stream ended"
    m = _CODE.search(error)
    if m:
        return {"5": "a server error (5XX)", "4": "a client error (4XX)"}.get(m.group(1), f"HTTP {m.group(1)}XX")
    first = _FFMPEG_PREFIX.sub("", error.split(" | ")[0]).strip()
    first = _URL.sub("(url)", first)
    return first[:120] or "the stream ended"


@dataclass
class _Outage:
    channel: str
    name: str
    since: float  # monotonic
    since_wall: datetime
    error: str
    refused: list[datetime] = field(default_factory=list)  # reconnects answered with an error
    reported: bool = False  # the "still down" message went out
    timer: asyncio.TimerHandle | None = None


class Interruptions:
    def __init__(self, send: Callable[[], Send | None], tz: str = "UTC", settle_s: float = 180.0, follow_up_s: float = 7200.0) -> None:
        self._send = send  # looked up per message: the notifier can be restarted by a reload
        self.tz = ZoneInfo(tz)
        self.settle_s = settle_s
        self.follow_up_s = follow_up_s
        self._open: dict[str, _Outage] = {}

    def active(self, channel: str) -> bool:
        return channel in self._open

    def begin(self, channel: str, name: str, error: str | None) -> None:
        """A stream of ``channel`` ended because no source could be played any more."""
        if channel in self._open:
            return  # another connection of the same channel; the first one tells the story
        o = _Outage(channel, name, time.monotonic(), self._now(), error or "")
        self._open[channel] = o
        o.timer = asyncio.get_running_loop().call_later(self.settle_s, self._settle, channel)

    def retry_failed(self, channel: str, error: str | None) -> bool:
        """A new connection to ``channel`` could not start. True when that is part of a
        known interruption (the caller then keeps it out of the notifications)."""
        o = self._open.get(channel)
        if o is None:
            return False
        o.refused.append(self._now())
        if error:
            o.error = error
        return True

    def recovered(self, channel: str) -> None:
        o = self._open.pop(channel, None)
        if o is None:
            return
        if o.timer is not None:
            o.timer.cancel()
        gap = time.monotonic() - o.since
        if o.reported:
            if gap <= self.follow_up_s:
                self._notify(f"{o.name} is back", f"The channel plays again since {self._clock(self._now())}, {_duration(gap)} after the provider cut it.", 2, ["white_check_mark"])
            return
        lines = [self._what(o)]
        if o.refused:
            lines.append(f"New connections at {', '.join(self._clock(t) for t in o.refused)} failed too.")
        lines.append(f"It played again at {self._clock(self._now())}. A recording in progress continues in a new part, which Pitlane joins to the episode.")
        self._notify(f"{o.name} dropped for {_duration(gap)}", "\n".join(lines), 2, ["electric_plug"])

    # ------------------------------------------------------------------ internals
    def _settle(self, channel: str) -> None:
        o = self._open.get(channel)
        if o is None or o.reported:
            return
        o.reported = True
        o.timer = asyncio.get_running_loop().call_later(self.follow_up_s, self._forget, channel, o)
        lines = [self._what(o)]
        if o.refused:
            lines.append(
                f"New connections at {', '.join(self._clock(t) for t in o.refused)} failed too. If Plex was recording, it usually"
                " does not retry after that: the rest of this programme is not recorded, and the next programme tunes again."
            )
            priority = 4
        else:
            lines.append("Nothing has reconnected since (a viewer may have stopped, or the programme ended).")
            priority = 3
        self._notify(f"{o.name} interrupted by the provider", "\n".join(lines), priority, ["warning"])

    def _forget(self, channel: str, o: _Outage) -> None:
        if self._open.get(channel) is o:
            del self._open[channel]

    def _notify(self, title: str, message: str, priority: int, tags: list[str]) -> None:
        log.info("provider interruption", extra={"title": title, "detail": message, "notify": False})
        send = self._send()
        if send is not None:
            send(f"Pitlane: {title}", message, priority, tags)

    def _what(self, o: _Outage) -> str:
        return f"The provider's stream stopped at {self._clock(o.since_wall)} and reconnecting failed: {describe(o.error)}."

    def _now(self) -> datetime:
        return datetime.now(self.tz)

    @staticmethod
    def _clock(t: datetime) -> str:
        return t.strftime("%H:%M:%S")


def _duration(seconds: float) -> str:
    s = round(seconds)
    if s < 120:
        return f"{s} s"
    if s < 7200:
        return f"{s // 60} min"
    return f"{s // 3600} h {s % 3600 // 60} min"

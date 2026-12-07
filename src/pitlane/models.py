"""Domain model (docs/architecture.md, "Data model")."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class SessionType(StrEnum):
    FP1 = "FP1"
    FP2 = "FP2"
    FP3 = "FP3"
    SQ = "SQ"
    SPRINT = "SPRINT"
    QUALI = "QUALI"
    RACE = "RACE"
    SUPP = "SUPP"


SESSION_TITLES: dict[SessionType, str] = {
    SessionType.FP1: "Practice 1",
    SessionType.FP2: "Practice 2",
    SessionType.FP3: "Practice 3",
    SessionType.SQ: "Sprint Qualifying",
    SessionType.SPRINT: "Sprint",
    SessionType.QUALI: "Qualifying",
    SessionType.RACE: "Race",
}

DEFAULT_NOMINAL_MINUTES: dict[SessionType, int] = {
    SessionType.FP1: 60,
    SessionType.FP2: 60,
    SessionType.FP3: 60,
    SessionType.SQ: 45,
    SessionType.SPRINT: 60,
    SessionType.QUALI: 60,
    SessionType.RACE: 120,
}

# docs/epg.md "Normalization": order within the weekend.
NORMAL_ORDER: dict[SessionType, int] = {
    SessionType.FP1: 1,
    SessionType.FP2: 2,
    SessionType.FP3: 3,
    SessionType.QUALI: 4,
    SessionType.RACE: 5,
}
SPRINT_ORDER: dict[SessionType, int] = {
    SessionType.FP1: 1,
    SessionType.SQ: 2,
    SessionType.SPRINT: 3,
    SessionType.QUALI: 4,
    SessionType.RACE: 5,
}

# docs/epg.md "Episode numbering". Within a round (episode round × 100 + slot), Plex orders
# a season by episode number, so the numbers follow the airing order:
#   session in position o (1..5)          slot o × 10          (10, 20, 30, 40, 50)
#   programme after session o             slot o × 10 + 1..4   (Post-Qualifying Analysis = 41)
#   programme before session o            slot o × 10 - 5..-1  (a pre-race build-up = 45)
#   "(continued)" slots (EPG-8)           slots 60..89         (joined into the session's file)
#   supplementary items with no session   slots 90..99         (drop folder, downloads)
SESSION_STEP = 10
AFTER_SLOTS = 4
BEFORE_SLOTS = 5
CONTINUATION_FIRST = 60
CONTINUATION_SLOTS = 6
EXTRAS_FIRST = 90


def episode_number(round_: int, order: int) -> int:
    """``episode_no = round × 100 + order × 10`` (docs/epg.md, "Episode numbering")."""
    return round_ * 100 + order * SESSION_STEP


def _session_order(session_episode: int) -> tuple[int, int]:
    rnd, slot = divmod(session_episode, 100)
    order, rest = divmod(slot, SESSION_STEP)
    if rest or not 1 <= order <= 5:
        raise ValueError(f"E{session_episode} is not a session's episode number")
    return rnd, order


def supplementary_episode_number(session_episode: int, after: bool, k: int) -> int:
    """The ``k``-th (1-based) programme after (or before) a session, numbered next to it."""
    _session_order(session_episode)  # raises for a number that is not a session
    if after:
        if not 1 <= k <= AFTER_SLOTS:
            raise ValueError(f"at most {AFTER_SLOTS} programmes after a session")
        return session_episode + k
    if not 1 <= k <= BEFORE_SLOTS:
        raise ValueError(f"at most {BEFORE_SLOTS} programmes before a session")
    return session_episode - BEFORE_SLOTS - 1 + k


def is_supplementary(episode_no: int) -> bool:
    """True for programmes around a session and for extras; False for sessions and "(continued)" slots."""
    slot = episode_no % 100
    if CONTINUATION_FIRST <= slot < EXTRAS_FIRST:
        return False
    return slot % SESSION_STEP != 0 and SESSION_STEP - BEFORE_SLOTS <= slot or slot >= EXTRAS_FIRST


def continuation_episode_number(session_episode: int, k: int) -> int:
    """Episode number of the ``k``-th (1-based) "(continued)" slot of a session."""
    rnd, order = _session_order(session_episode)
    if not 1 <= k <= CONTINUATION_SLOTS:
        raise ValueError("continuation outside the reserved range")
    return rnd * 100 + CONTINUATION_FIRST + (order - 1) * CONTINUATION_SLOTS + k - 1


def continuation_of(episode_no: int) -> tuple[int, int] | None:
    """``(session episode number, k)`` for a "(continued)" episode number, else None."""
    rnd, slot = divmod(episode_no, 100)
    idx = slot - CONTINUATION_FIRST
    if not 0 <= idx < 5 * CONTINUATION_SLOTS:
        return None
    return episode_number(rnd, idx // CONTINUATION_SLOTS + 1), idx % CONTINUATION_SLOTS + 1


@dataclass
class Event:
    id: str  # "2026-16"
    season: int
    round: int
    name: str
    circuit: str
    locality: str
    country: str
    is_sprint_weekend: bool
    sessions: list["Session"] = field(default_factory=list)

    def session(self, type_: SessionType) -> "Session | None":
        for s in self.sessions:
            if s.type == type_:
                return s
        return None


@dataclass
class Session:
    id: str  # "2026-16-RACE"
    event_id: str
    season: int
    round: int
    type: SessionType
    title: str
    starts_at: datetime  # UTC
    nominal_minutes: int
    episode_no: int
    date_only: bool = False  # Jolpica gave no time (docs/epg.md)

    @property
    def onscreen(self) -> str:
        return f"S{self.season}E{self.episode_no:04d}"

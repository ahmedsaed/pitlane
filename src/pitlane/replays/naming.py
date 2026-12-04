"""Library naming scheme (REP-3, REP-7; docs/replays.md "Library layout").

Deterministic: the same (series, session, title, container) always yields the
same relative path.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

_BAD = re.compile(r'[/\\:*?"<>|]')


def sanitize(name: str) -> str:
    """Remove ``/\\:*?"<>|`` and collapse whitespace."""
    s = _BAD.sub("", name)
    s = re.sub(r"\s+", " ", s).strip()
    return s.strip(".") or "untitled"


def season_dir(series_title: str, season: int) -> PurePosixPath:
    return PurePosixPath(sanitize(series_title)) / f"Season {season}"


def episode_filename(series_title: str, season: int, episode_no: int, event_name: str, title: str, ext: str) -> str:
    ext = ext if ext.startswith(".") else f".{ext}"
    return sanitize(f"{series_title} - S{season}E{episode_no:04d} - {event_name} - {title}") + ext.lower()


def episode_path(series_title: str, season: int, episode_no: int, event_name: str, title: str, ext: str) -> PurePosixPath:
    return season_dir(series_title, season) / episode_filename(series_title, season, episode_no, event_name, title, ext)


# An episode recorded in parts with different codecs (the provider changed format mid-session,
# LIVE-14) is filed as "<episode> - pt1.ts", "<episode> - pt2.ts", ...: Plex stacks such files
# into one episode and plays them in order, each in its own format (verified 2026-12-04).
_PART = re.compile(r" - pt(\d+)$")


def part_no(path: PurePosixPath | str) -> int | None:
    """1, 2, ... for "<episode> - ptN.ext", None for a file that is not a part."""
    m = _PART.search(PurePosixPath(path).stem)
    return int(m.group(1)) if m else None


def part_path(path: PurePosixPath | str, n: int):  # same type as ``path``
    """The path of part ``n`` of the episode that ``path`` (a part or the plain file) belongs to."""
    stem = _PART.sub("", path.stem)  # type: ignore[union-attr]
    return path.with_name(f"{stem} - pt{n}{path.suffix}")  # type: ignore[union-attr]


def extras_path(series_title: str, season: int, event_name: str, title: str, ext: str) -> PurePosixPath:
    """``supplementary_mode: extras`` → ``Season YYYY/Extras/<title>.ext``."""
    ext = ext if ext.startswith(".") else f".{ext}"
    return season_dir(series_title, season) / "Extras" / (sanitize(f"{event_name} - {title}") + ext.lower())

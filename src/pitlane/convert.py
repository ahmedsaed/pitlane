"""Live stream checks: squeezed SD (LIVE-13) and mid-recording format changes (LIVE-14).

The relay passes a stream through untouched and checks it with a local ffprobe on bytes
it already has (the panel is not contacted): the first ~1 MB at tune-in, every minute,
and right after the source reconnects or fails over.

- **Squeezed SD** (LIVE-13): a 16:9 picture stored as 720x576 pixels and flagged 64:45.
  Samsung TVs' system player ignores the flag and shows it squeezed, in Plex and every
  other app. It is scaled to square pixels (1024x576) with x264 on the CPU (about 0.6 of
  a core); audio is copied.
- **Format change** (LIVE-14): Plex's DVR fixes the video and audio formats when its
  recorder starts and keeps them for the whole recording, including reconnects its
  recorder makes by itself after a stall. When the provider changes format (2026-11-22:
  HEVC + E-AC-3 HD came back as H.264 + AAC SD), Plex writes the new data under the old
  labels: the rest of the recording cannot be played and the next programme on that
  recorder fails. When the stream's formats change, the relay ends the connection
  cleanly instead; Plex then finishes that part and starts a fresh recorder, which reads
  the new formats (observed 2026-11-28: a new part after ~37 s). The formats last served
  on each channel are remembered, so a connection that continues a recording (within
  ``INHERIT_S`` of the previous one) in another format is ended before it sends anything.
  The replay pipeline joins the parts, converting a part when the formats differ.

Everything else, including a resolution change in the same codec, passes through.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from collections import deque
from dataclasses import dataclass
from typing import AsyncIterator, Callable

from .logging import get_logger
from .relay import CHUNK, PipedFfmpeg, ProcessTracker, ffmpeg_binary

log = get_logger("convert")

START_BYTES = 1_000_000  # held back at tune-in for the first check (~3 s of SD; panels send it in their start-up burst)
START_WAIT_S = 1.5  # …or this long, whichever comes first (NFR-1: tune within 3 s)
WINDOW_BYTES = 1_500_000  # what the periodic check looks at
CHECK_EVERY_S = 60.0
RETRY_S = 5.0  # next check when the last one could not read the stream
PROBE_TIMEOUT_S = 8.0
MAX_SD_HEIGHT = 576
INHERIT_S = 60.0  # a connection this soon after the previous one on the channel continues its recording

SQUARE_X264 = [
    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-maxrate", "6M", "-bufsize", "12M", "-pix_fmt", "yuv420p",
    "-force_key_frames", "expr:gte(t,n_forced*2)", "-sc_threshold", "0",
]  # fmt: skip


@dataclass(frozen=True)
class Picture:
    width: int
    height: int
    sar: str  # "64:45"; "1:1", "0:1" or "" when square or unknown

    def _sar(self) -> tuple[int, int] | None:
        num, _, den = self.sar.partition(":")
        try:
            n, d = int(num), int(den)
        except ValueError:
            return None
        return (n, d) if n > 0 and d > 0 and n != d else None

    @property
    def target(self) -> tuple[int, int] | None:
        """Square-pixel size to convert this SD picture to, or None to leave it."""
        if self.height > MAX_SD_HEIGHT:
            return None
        sar = self._sar()
        if sar is None:  # square pixels (or no flag): shown as stored everywhere
            return None
        width = int(round(self.width * sar[0] / sar[1] / 2)) * 2
        return None if width == self.width else (width, self.height)

    @property
    def squeezed_sd(self) -> bool:
        return self.target is not None

    def __str__(self) -> str:
        return f"{self.width}x{self.height} SAR {self.sar or '?'}"


@dataclass(frozen=True)
class Formats:
    """Codecs of a stream: what Plex's recorder sees."""

    video: str
    audio: str | None = None
    channels: int | None = None

    def __str__(self) -> str:
        return f"{self.video}/{self.audio or '-'}{f' {self.channels}ch' if self.channels else ''}"

    def same_codecs(self, other: "Formats") -> bool:
        """What Plex's recorder cannot follow: a codec change. A new channel count or
        resolution in the same codecs is not a reason to restart (each restart is a gap)."""
        return (self.video, self.audio) == (other.video, other.audio)


@dataclass(frozen=True)
class StreamInfo:
    picture: Picture
    formats: Formats


def served(info: StreamInfo, square_sd: bool = True) -> Formats:
    """The formats Plex receives: the stream's own, with H.264 video when the SD fix runs."""
    if square_sd and info.picture.squeezed_sd:
        return Formats("h264", info.formats.audio, info.formats.channels)
    return info.formats


def square_args(width: int, height: int) -> list[str]:
    vf = f"bwdif=mode=send_frame:deint=interlaced,scale={width}:{height}:flags=lanczos,setsar=1"
    return [
        ffmpeg_binary(), "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "mpegts", "-i", "pipe:0",
        "-map", "0:v:0", "-map", "0:a?", "-vf", vf, *SQUARE_X264, "-c:a", "copy", "-copyts",
        "-f", "mpegts", "-mpegts_flags", "+resend_headers", "-muxdelay", "0", "pipe:1",
    ]  # fmt: skip


async def probe_stream(data: bytes) -> StreamInfo | None:
    """Picture and codecs of the first video and audio stream in MPEG-TS ``data``."""
    exe = shutil.which("ffprobe")
    if not exe or not data:
        return None
    proc = await asyncio.create_subprocess_exec(
        exe, "-v", "error", "-f", "mpegts", "-i", "pipe:0",
        "-show_entries", "stream=codec_type,codec_name,width,height,sample_aspect_ratio,channels", "-of", "json",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    try:
        out, _ = await asyncio.wait_for(proc.communicate(data), PROBE_TIMEOUT_S)
    except (TimeoutError, BrokenPipeError, ConnectionResetError):
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        return None
    try:
        streams = json.loads(out or b"{}").get("streams") or []
    except ValueError:
        return None
    video = next((s for s in streams if s.get("codec_type") == "video" and s.get("width")), None)
    if video is None:
        return None
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    return StreamInfo(
        Picture(int(video["width"]), int(video["height"]), str(video.get("sample_aspect_ratio") or "")),
        Formats(video["codec_name"], audio.get("codec_name") if audio else None, audio.get("channels") if audio else None),
    )


class ChannelFormats:
    """LIVE-14: the formats last served on each channel, and whether a new connection
    continues a recording (another one is open, or one ended within ``INHERIT_S``)."""

    def __init__(self) -> None:
        self._formats: dict[str, Formats] = {}
        self._live: dict[str, int] = {}
        self._ended: dict[str, float] = {}

    def begin(self, channel: str) -> Formats | None:
        """A new connection; the formats of the recording it continues, if any."""
        continuing = self._live.get(channel, 0) > 0 or time.monotonic() - self._ended.get(channel, -1e9) <= INHERIT_S
        self._live[channel] = self._live.get(channel, 0) + 1
        return self._formats.get(channel) if continuing else None

    def set(self, channel: str, formats: Formats) -> None:
        self._formats[channel] = formats

    def end(self, channel: str) -> None:
        self._live[channel] = max(0, self._live.get(channel, 0) - 1)
        if not self._live[channel]:
            self._ended[channel] = time.monotonic()


class LiveConverter:
    """Wraps a relay byte stream; see the module docstring."""

    def __init__(
        self,
        channel: str,
        tracker: ProcessTracker | None = None,
        *,
        memory: ChannelFormats | None = None,
        square_sd: bool = True,
        restart_on_change: bool = True,
        source_marker: Callable[[], float] | None = None,
    ) -> None:
        self.channel = channel
        self.tracker = tracker
        self.memory = memory if restart_on_change else None
        self.square_sd = square_sd
        self.source_marker = source_marker or (lambda: 0.0)
        self.info: StreamInfo | None = None
        self.formats: Formats | None = None  # what this connection serves
        self.expected: Formats | None = None  # what the recording it continues was serving
        self.ended_for_change = False
        self.check_every = CHECK_EVERY_S
        self._size: tuple[int, int] | None = None  # what the running encoder outputs
        self._enc: PipedFfmpeg | None = None
        self._reader: asyncio.Task | None = None
        self._out: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=64)
        self._failed = False  # the encoder broke once: plain passthrough for the rest of the stream

    @property
    def picture(self) -> Picture | None:
        return self.info.picture if self.info else None

    @property
    def active(self) -> bool:
        return self._enc is not None

    async def run(self, chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
        if self.memory is not None:
            self.expected = self.memory.begin(self.channel)
        feeder = asyncio.get_running_loop().create_task(self._feed(chunks))
        try:
            while True:
                item = await self._out.get()
                if item is None:
                    break
                yield item
            await feeder  # re-raise what ended the upstream
        finally:
            feeder.cancel()
            try:
                await feeder
            except (asyncio.CancelledError, Exception):
                pass
            await self._stop_encoder(drain=False)
            if self.memory is not None:
                self.memory.end(self.channel)

    async def _feed(self, chunks: AsyncIterator[bytes]) -> None:
        window: deque[bytes] = deque()
        window_len = 0
        held: list[bytes] | None = []  # bytes waiting for a check before they may be sent
        held_since = time.monotonic()
        checking: asyncio.Task | None = None
        next_check = 0.0
        marker = self.source_marker()
        try:
            async for chunk in chunks:
                if self.source_marker() != marker:  # the source reconnected or failed over: check it now
                    marker = self.source_marker()
                    window.clear()
                    window_len = 0
                    if held is None and self.memory is not None:
                        held, held_since = [], time.monotonic()
                window.append(chunk)
                window_len += len(chunk)
                while window_len - len(window[0]) >= WINDOW_BYTES:
                    window_len -= len(window.popleft())
                if held is not None:
                    held.append(chunk)
                    if window_len < START_BYTES and time.monotonic() - held_since < START_WAIT_S:
                        continue
                    if not await self._apply(await probe_stream(b"".join(window))):
                        return  # format change: end the connection, send nothing more
                    pending, held = held, None
                    for c in pending:
                        await self._emit(c)
                    next_check = time.monotonic() + (self.check_every if self.info else RETRY_S)
                    continue
                if checking is not None and checking.done():
                    if not await self._apply(checking.result()):
                        return
                    checking = None
                elif checking is None and time.monotonic() >= next_check:
                    checking = asyncio.get_running_loop().create_task(probe_stream(b"".join(window)))
                    next_check = time.monotonic() + (self.check_every if self.info else RETRY_S)
                await self._emit(chunk)
            if held:  # the stream ended before the check
                for c in held:
                    await self._emit(c)
        finally:
            if checking is not None:
                checking.cancel()
            await self._stop_encoder(drain=not self.ended_for_change)
            await self._out.put(None)

    async def _apply(self, info: StreamInfo | None) -> bool:
        """Act on a check. False: the formats changed and the connection must end."""
        if info is None:
            return True
        now = served(info, self.square_sd)
        reference = self.formats or self.expected
        if self.memory is not None and reference is not None and not now.same_codecs(reference):
            log.warning(
                "stream format changed; ending the connection so Plex starts a new recording part",
                extra={"channel": self.channel, "from": str(reference), "to": str(now), "picture": str(info.picture),
                       "continuing": self.formats is None},
            )  # fmt: skip
            self.memory.set(self.channel, now)
            self.ended_for_change = True
            return False
        if self.formats is None and self.memory is not None:
            self.memory.set(self.channel, now)
        self.formats = now
        changed = info != self.info
        self.info = info
        if self._failed:
            return True
        target = info.picture.target if self.square_sd else None
        if target is not None and target != self._size:
            log.info("squeezed SD picture; converting to square pixels", extra={"channel": self.channel, "picture": str(info.picture), "to": f"{target[0]}x{target[1]}"})
            await self._stop_encoder(drain=True)
            await self._start_encoder(target)
        elif target is None and self._enc is not None:
            log.info("picture no longer squeezed SD; passing through", extra={"channel": self.channel, "picture": str(info.picture)})
            await self._stop_encoder(drain=True)
        elif changed:
            log.debug("stream", extra={"channel": self.channel, "picture": str(info.picture), "formats": str(info.formats)})
        return True

    async def _emit(self, chunk: bytes) -> None:
        enc = self._enc
        if enc is None:
            await self._out.put(chunk)
            return
        try:
            assert enc.proc and enc.proc.stdin
            enc.proc.stdin.write(chunk)
            await enc.proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, AssertionError):
            log.warning("square-pixel encoder failed; passing the stream through", extra={"channel": self.channel, "error": enc.error_text()})
            self._failed = True
            await self._stop_encoder(drain=True)
            await self._out.put(chunk)

    async def _start_encoder(self, size: tuple[int, int]) -> None:
        enc = PipedFfmpeg(square_args(*size), self.tracker)
        await enc.start()
        self._enc, self._size = enc, size
        self._reader = asyncio.get_running_loop().create_task(self._read(enc))

    async def _read(self, enc: PipedFfmpeg) -> None:
        while True:
            data = await enc.read(CHUNK)
            if not data:
                return
            await self._out.put(data)

    async def _stop_encoder(self, drain: bool) -> None:
        enc, reader = self._enc, self._reader
        self._enc = self._reader = None
        self._size = None
        if enc is None:
            return
        try:
            if drain and enc.proc and enc.proc.stdin and reader is not None:
                enc.proc.stdin.close()  # let it flush what it has
                try:
                    await asyncio.wait_for(asyncio.shield(reader), 10)
                except (TimeoutError, Exception):
                    pass
        finally:
            if reader is not None:
                reader.cancel()
            await enc.aclose()

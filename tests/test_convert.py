"""LIVE-13 / LIVE-14: squeezed SD is fixed on the CPU; a codec change ends the stream so Plex
starts a fresh recorder; everything else passes through untouched."""

from __future__ import annotations

import asyncio
import subprocess
import time
from pathlib import Path

import pytest

from conftest import needs_ffmpeg
from pitlane.convert import ChannelFormats, Formats, LiveConverter, Picture, probe_stream
from pitlane.relay import ProcessTracker


def make_ts(path: Path, size: str, sar: str, seconds: int = 6, vcodec: str = "libx264", acodec: str = "aac") -> bytes:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-vf", f"setsar={sar}", "-c:v", vcodec, *(["-preset", "ultrafast"] if vcodec == "libx264" else ["-b:v", "3M"]), "-g", "25",
         "-c:a", acodec, "-f", "mpegts", str(path)],
        check=True,
    )  # fmt: skip
    return path.read_bytes()


async def chunked(data: bytes, n: int = 64 * 1024, on_chunk=None):
    for i in range(0, len(data), n):
        if on_chunk:
            on_chunk(i)
        yield data[i : i + n]
        await asyncio.sleep(0)


async def run(data: bytes, on_chunk=None, **kw) -> tuple[bytes, LiveConverter, ProcessTracker]:
    tracker = ProcessTracker()
    conv = LiveConverter("test", tracker, **kw)
    out = b"".join([c async for c in conv.run(chunked(data, on_chunk=on_chunk))])
    return out, conv, tracker


def frames(data: bytes) -> int:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-f", "mpegts", "-i", "pipe:0", "-select_streams", "v:0", "-count_packets",
         "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0"],
        input=data, capture_output=True, check=True,
    ).stdout.decode()  # fmt: skip
    return int(out.split()[0].strip(","))


def test_picture_rule():
    assert Picture(720, 576, "64:45").target == (1024, 576)
    assert Picture(544, 576, "32:17").target == (1024, 576)
    assert Picture(720, 576, "16:15").target == (768, 576)  # flagged 4:3 stays 4:3
    assert Picture(720, 576, "1:1").target is None and Picture(720, 576, "").target is None  # square: as stored
    assert Picture(1024, 576, "0:1").target is None
    assert Picture(1440, 1080, "4:3").target is None  # HD is never re-encoded


def test_same_codecs():
    assert Formats("h264", "aac", 2).same_codecs(Formats("h264", "aac", 6))  # channels alone: no restart
    assert not Formats("hevc", "eac3", 6).same_codecs(Formats("h264", "aac", 2))
    assert not Formats("h264", "eac3", 6).same_codecs(Formats("h264", "aac", 6))


def test_channel_formats(monkeypatch):
    import pitlane.convert as conv

    mem = ChannelFormats()
    assert mem.begin("f1") is None
    mem.set("f1", Formats("hevc", "eac3", 6))
    assert mem.begin("f1") == Formats("hevc", "eac3", 6)  # overlapping reconnect
    mem.end("f1")
    mem.end("f1")
    assert mem.begin("f1") == Formats("hevc", "eac3", 6)  # right after the previous one ended
    mem.end("f1")
    monkeypatch.setattr(conv, "INHERIT_S", 0.0)
    time.sleep(0.01)
    assert mem.begin("f1") is None  # later: a new recording


@needs_ffmpeg
def test_squeezed_sd_becomes_square_on_the_cpu(tmp_path):
    data = make_ts(tmp_path / "in.ts", "720x576", "64/45")
    out, conv, tracker = asyncio.run(run(data))
    assert conv.picture == Picture(720, 576, "64:45")
    info = asyncio.run(probe_stream(out))
    assert info is not None and (info.picture.width, info.picture.height) == (1024, 576) and not info.picture.squeezed_sd
    assert frames(out) >= 145  # all 150 frames, including those held for the first check
    assert not tracker.live


@needs_ffmpeg
@pytest.mark.parametrize("size,sar", [("720x576", "1/1"), ("1280x720", "1/1")])
def test_other_pictures_pass_through_untouched(tmp_path, size, sar):
    data = make_ts(tmp_path / "in.ts", size, sar)
    out, conv, tracker = asyncio.run(run(data, memory=ChannelFormats()))
    assert out == data
    assert conv.picture is not None and not conv.picture.squeezed_sd
    assert not tracker.live


@needs_ffmpeg
def test_continuing_connection_in_other_codecs_is_ended_then_the_next_passes(tmp_path):
    """2026-11-22 (Las Vegas): after a stall Plex's recorder reconnected by itself and wrote
    H.264 under its HEVC labels. Such a connection is ended before it sends anything."""
    mem = ChannelFormats()
    mem.begin("test")
    mem.set("test", Formats("hevc", "eac3", 6))  # what the recording was serving
    mem.end("test")
    data = make_ts(tmp_path / "in.ts", "640x360", "1/1", vcodec="mpeg2video", acodec="mp2")
    out, conv, tracker = asyncio.run(run(data, memory=mem))
    assert out == b"" and conv.ended_for_change and not tracker.live
    # Plex then starts a fresh recorder: same codecs as remembered now, so it passes.
    out, conv, _ = asyncio.run(run(data, memory=mem))
    assert out == data and not conv.ended_for_change


@needs_ffmpeg
def test_codec_change_mid_stream_ends_it(tmp_path):
    first = make_ts(tmp_path / "a.ts", "640x360", "1/1")
    second = make_ts(tmp_path / "b.ts", "640x360", "1/1", vcodec="mpeg2video", acodec="mp2")
    marker = {"v": 1.0}

    def switch(offset: int) -> None:  # the relay failed over: the chunk with the new source's first bytes
        if offset + 64 * 1024 > len(first):
            marker["v"] = 2.0

    out, conv, tracker = asyncio.run(run(first + second, on_chunk=switch, memory=ChannelFormats(), source_marker=lambda: marker["v"]))
    assert conv.ended_for_change
    assert out == first[: len(out)]  # nothing of the new codecs got through
    assert not tracker.live


@needs_ffmpeg
def test_option_off_passes_codec_changes(tmp_path):
    mem = ChannelFormats()
    mem.begin("test")
    mem.set("test", Formats("hevc", "eac3", 6))
    mem.end("test")
    data = make_ts(tmp_path / "in.ts", "640x360", "1/1", vcodec="mpeg2video", acodec="mp2")
    out, conv, _ = asyncio.run(run(data, memory=mem, restart_on_change=False))
    assert out == data and not conv.ended_for_change


@needs_ffmpeg
def test_not_video_passes_through(tmp_path):
    data = b"\x47" + b"\x00" * 300_000
    out, conv, _ = asyncio.run(run(data))
    assert out == data and conv.picture is None

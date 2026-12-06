"""LIVE-15: a provider interruption is reported as one notification, with its outcome."""

from __future__ import annotations

import asyncio
import logging

from pitlane.interruptions import Interruptions, describe

PANEL_5XX = (
    "[in#0 @ 0x5f7eaebcc100] Error opening input: Server returned 5XX Server Error reply"
    " | Error opening input file http://panel.example.invalid:80/live/***/***/5396.ts."
    " | Error opening input files: Server returned 5XX Server Error reply"
)


def tracker(**kw) -> tuple[Interruptions, list[tuple]]:
    sent: list[tuple] = []
    return Interruptions(lambda: lambda *a: sent.append(a), **kw), sent


def test_describe_never_names_the_panel():
    assert describe(PANEL_5XX) == "a server error (5XX)"
    assert describe("HTTP 404 Not Found") == "a client error (4XX)"
    assert describe("stalled for 30s") == "stalled for 30s"
    assert describe("[in#0 @ 0x1] Connection refused to http://panel.example.invalid/x/y") == "Connection refused to (url)"
    assert describe(None) == "the stream ended"


async def test_back_within_settle_is_one_low_priority_message():
    t, sent = tracker(settle_s=0.2)
    t.begin("f1-main", "F1 Main Feed", PANEL_5XX)
    t.begin("f1-main", "F1 Main Feed", "something else")  # a second connection of the channel
    assert t.retry_failed("f1-main", PANEL_5XX)  # Plex came back too early
    assert not t.retry_failed("f1-alt", PANEL_5XX)  # not interrupted: a normal "tune failed"
    t.recovered("f1-main")
    await asyncio.sleep(0.3)  # the settle timer was cancelled
    assert len(sent) == 1
    title, message, priority, _tags = sent[0]
    assert title.startswith("Pitlane: F1 Main Feed dropped for ") and title.endswith(" s")
    assert "a server error (5XX)" in message and "New connections at" in message and "new part" in message
    assert "panel.example.invalid" not in message and priority == 2
    assert not t.active("f1-main")
    t.recovered("f1-main")  # nothing open: no message
    assert len(sent) == 1


async def test_still_down_then_back():
    t, sent = tracker(settle_s=0.1)
    t.begin("f1-main", "F1 Main Feed", PANEL_5XX)
    t.retry_failed("f1-main", PANEL_5XX)
    await asyncio.sleep(0.2)
    assert len(sent) == 1
    title, message, priority, _ = sent[0]
    assert title == "Pitlane: F1 Main Feed interrupted by the provider"
    assert priority == 4 and "rest of this programme is not recorded" in message
    t.retry_failed("f1-main", PANEL_5XX)  # still part of the same interruption: no new message
    t.recovered("f1-main")  # the next programme tunes fine
    assert len(sent) == 2 and sent[1][0] == "Pitlane: F1 Main Feed is back" and sent[1][2] == 2


async def test_nobody_reconnected():
    t, sent = tracker(settle_s=0.05, follow_up_s=0.05)
    t.begin("f1-main", "F1 Main Feed", "stalled for 30s")
    await asyncio.sleep(0.2)
    assert len(sent) == 1 and sent[0][2] == 3 and "Nothing has reconnected" in sent[0][1]
    assert not t.active("f1-main")  # forgotten after follow_up_s: a later tune says nothing
    t.recovered("f1-main")
    assert len(sent) == 1


async def test_no_notifier_still_logs(caplog):
    caplog.set_level(logging.INFO, logger="pitlane")
    t = Interruptions(lambda: None, settle_s=10)
    t.begin("f1-main", "F1 Main Feed", PANEL_5XX)
    t.recovered("f1-main")
    rec = [r for r in caplog.records if r.getMessage() == "provider interruption"]
    assert rec and rec[0].notify is False and "dropped" in rec[0].title

"""EPG-1 … EPG-7: calendar normalization, episode numbering, XMLTV golden files."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from xml.etree import ElementTree as ET

import httpx
import pytest

from conftest import FIXTURES, assert_golden, jolpica_fixture
from pitlane.calendar.jolpica import Calendar, JolpicaClient, normalize_schedule
from pitlane.config import parse_config
from pitlane.http import FetchClient
from pitlane.models import SessionType
from pitlane.xmltv import build_programmes, render_xmltv

BASE = "http://192.168.1.10:5004"


def make_cfg(**epg):
    return parse_config(
        {
            "channels": [
                {"id": "f1-main", "guide_number": 101, "name": "F1 Main Feed", "series": ["f1"], "logo": "/config/logos/f1-main.png"},
                {"id": "f1-alt", "guide_number": 102, "name": "F1 Alternate", "series": ["f1"]},
                {"id": "news", "guide_number": 200, "name": "Paddock News"},
            ],
            "epg": {"days_back": 1, "days_ahead": 3, **epg},
        },
        environ={},
    )


# ------------------------------------------------------------------ normalization


def test_normal_weekend_numbering(calendar_2026):
    ev = calendar_2026.event("2026-17")
    assert ev and not ev.is_sprint_weekend
    got = {s.type: s.episode_no for s in ev.sessions}
    assert got == {
        SessionType.FP1: 1710,
        SessionType.FP2: 1720,
        SessionType.FP3: 1730,
        SessionType.QUALI: 1740,
        SessionType.RACE: 1750,
    }
    race = ev.session(SessionType.RACE)
    assert race.onscreen == "S2026E1750"
    assert race.starts_at == datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
    assert race.nominal_minutes == 120


def test_sprint_weekend_numbering(calendar_2026):
    ev = calendar_2026.event("2026-18")
    assert ev.is_sprint_weekend
    got = {s.type: s.episode_no for s in ev.sessions}
    assert got == {
        SessionType.FP1: 1810,
        SessionType.SQ: 1820,
        SessionType.SPRINT: 1830,
        SessionType.QUALI: 1840,
        SessionType.RACE: 1850,
    }
    assert ev.session(SessionType.SQ).nominal_minutes == 45


def test_round_one_episode(calendar_2026):
    assert calendar_2026.event("2026-1").session(SessionType.RACE).episode_no == 150


def test_date_only_sessions(calendar_2026):
    ev = calendar_2026.event("2026-20")
    assert all(s.date_only for s in ev.sessions)
    assert ev.session(SessionType.RACE).starts_at == datetime(2026, 11, 8, tzinfo=UTC)


def test_sprint_shootout_alias_and_legacy_fp2():
    doc = {
        "MRData": {
            "RaceTable": {
                "Races": [
                    {
                        "season": "2023",
                        "round": "4",
                        "raceName": "Test GP",
                        "Circuit": {"circuitName": "C", "Location": {"locality": "L", "country": "X"}},
                        "date": "2023-04-30",
                        "time": "11:00:00Z",
                        "FirstPractice": {"date": "2023-04-28", "time": "09:30:00Z"},
                        "SecondPractice": {"date": "2023-04-29", "time": "08:30:00Z"},
                        "SprintShootout": {"date": "2023-04-29", "time": "08:30:00Z"},
                        "Sprint": {"date": "2023-04-29", "time": "13:30:00Z"},
                        "Qualifying": {"date": "2023-04-28", "time": "13:00:00Z"},
                    }
                ]
            }
        }
    }
    (ev,) = normalize_schedule(doc)
    types = {s.type: s.episode_no for s in ev.sessions}
    assert types[SessionType.SQ] == 420
    # QA-003: FP2 collides with SQ's slot on a sprint weekend → skipped, never duplicated.
    assert SessionType.FP2 not in types
    assert len(set(types.values())) == len(types)


def test_configured_durations():
    cfg = make_cfg(durations={"RACE": "150m"})
    (ev,) = [e for e in normalize_schedule(jolpica_fixture("2026-races.json"), cfg.epg.nominal_minutes) if e.round == 17]
    assert ev.session(SessionType.RACE).nominal_minutes == 150


# ------------------------------------------------------------------ calendar fetch + cache


async def test_jolpica_fetch_cache_and_offline(tmp_path):
    calls = []
    body = (FIXTURES / "jolpica" / "2026-races.json").read_bytes()
    empty = (FIXTURES / "jolpica" / "2027-races.json").read_bytes()

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        return httpx.Response(200, content=body if "/2026/" in req.url.path else empty)

    http = FetchClient(transport=httpx.MockTransport(handler))
    client = JolpicaClient(http, tmp_path / "jolpica")
    cal = await client.load_calendar("auto", now=datetime(2026, 10, 9, tzinfo=UTC))
    assert len(cal.events) == 6
    assert calls[0] == "https://api.jolpi.ca/ergast/f1/2026/races/?format=json"
    assert (tmp_path / "jolpica" / "2026-races.json").exists()

    def down(req):
        raise httpx.ConnectError("unreachable")

    offline = JolpicaClient(FetchClient(transport=httpx.MockTransport(down)), tmp_path / "jolpica")
    offline.policy.retries = 0
    cal2 = await offline.load_calendar([2026], now=datetime(2026, 10, 9, tzinfo=UTC))
    assert [e.id for e in cal2.events] == [e.id for e in cal.events]
    await http.aclose()


# ------------------------------------------------------------------ XMLTV


def test_golden_normal_weekend(calendar_2026):
    cfg = make_cfg()
    out = render_xmltv(cfg, {"f1": calendar_2026}, datetime(2026, 10, 9, 8, 0, tzinfo=UTC), BASE)
    assert_golden("xmltv-normal-weekend.xml", out)


def test_golden_sprint_weekend_dst(calendar_2026):
    # EU summer time ends 2026-10-25 01:00 UTC, inside this window; local times
    # in filler labels switch from BST to GMT while all programme times stay UTC.
    cfg = make_cfg(
        timezone="Europe/London",
        manual=[
            {
                "channel": "f1-main",
                "title": "Pre-Race Build-Up",
                "relative_to": "RACE",
                "offset": "-90m",
                "duration": "75m",
                "supplementary_index": 1,
            }
        ],
    )
    out = render_xmltv(cfg, {"f1": calendar_2026}, datetime(2026, 10, 23, 6, 0, tzinfo=UTC), BASE)
    assert_golden("xmltv-sprint-weekend-dst.xml", out)
    text = out.decode()
    assert "BST" in text and "GMT" in text


def test_xmltv_example_programme_matches_spec(calendar_2026):
    cfg = make_cfg()
    out = render_xmltv(cfg, {"f1": calendar_2026}, datetime(2026, 10, 9, 8, 0, tzinfo=UTC), BASE)
    root = ET.fromstring(out)
    race = [
        p
        for p in root.findall("programme")
        if p.get("channel") == "f1-main.pitlane" and p.findtext("episode-num[@system='onscreen']") == "S2026E1750"
    ]
    assert len(race) == 1
    p = race[0]
    assert p.get("start") == "20261011115000 +0000"  # official 12:00 − 10 min pre-roll
    assert p.get("stop") == "20261011142000 +0000"  # official + 120 + 20 (QA-001)
    assert p.findtext("title") == "Formula 1"
    assert p.findtext("sub-title") == "Singapore Grand Prix – Race"
    assert p.findtext("desc") == "Round 17 of the 2026 season at Marina Bay Street Circuit, Singapore."
    assert [c.text for c in p.findall("category")] == ["Sports", "Motorsport"]
    assert p.findtext("episode-num[@system='xmltv_ns']") == "2025.1749."
    assert p.findtext("date") == "20261011"
    assert p.find("new") is not None
    ch = root.find("channel[@id='f1-main.pitlane']")
    assert [d.text for d in ch.findall("display-name")] == ["F1 Main Feed", "101"]
    assert ch.find("icon").get("src") == f"{BASE}/static/logos/f1-main.png"


def _check_invariants(progs, w_start, w_end, filler_max):
    for p in progs:
        assert p.stop > p.start
        if p.is_filler:
            assert p.stop - p.start <= filler_max
            assert not p.new
            # split at midnight (UTC in these configs)
            assert p.start.date() == (p.stop - timedelta(microseconds=1)).date()
    for a, b in zip(progs, progs[1:]):
        assert a.stop <= b.start, "programmes overlap"
        assert a.stop == b.start or not (w_start <= a.stop < w_end), "gap in guide"


@pytest.mark.parametrize("now", [datetime(2026, 10, 9, 8, tzinfo=UTC), datetime(2026, 10, 23, 6, tzinfo=UTC)])
def test_no_overlaps_no_gaps(calendar_2026, now):
    cfg = make_cfg(pre_roll="60m", post_roll={"default": "90m"})  # force overlaps
    from pitlane.xmltv import guide_window

    w_start, w_end = guide_window(now, cfg)
    for ch, progs in build_programmes(cfg, {"f1": calendar_2026}, now).items():
        assert progs, ch
        assert progs[0].start <= w_start and progs[-1].stop >= w_end
        _check_invariants(progs, w_start, w_end, cfg.epg.filler_max)


def test_only_tagged_channels_get_sessions(calendar_2026):
    cfg = make_cfg()
    progs = build_programmes(cfg, {"f1": calendar_2026}, datetime(2026, 10, 9, 8, tzinfo=UTC))
    assert all(p.is_filler for p in progs["news"])
    assert any(not p.is_filler for p in progs["f1-main"])
    # EPG-6: same series title on every session programme
    assert {p.title for p in progs["f1-main"] if not p.is_filler} == {"Formula 1"}


def test_xmltv_deterministic(calendar_2026):
    cfg = make_cfg()
    now = datetime(2026, 10, 9, 8, tzinfo=UTC)
    a = render_xmltv(cfg, {"f1": calendar_2026}, now, BASE)
    b = render_xmltv(cfg, {"f1": Calendar(list(reversed(calendar_2026.events)))}, now, BASE)
    assert a == b


def test_escaping():
    cfg = parse_config({"channels": [{"id": "a", "guide_number": 1, "name": "Tom & <Jerry>"}]}, environ={})
    out = render_xmltv(cfg, {}, datetime(2026, 1, 1, tzinfo=UTC), BASE)
    ET.fromstring(out)
    assert b"Tom &amp; &lt;Jerry&gt;" in out


def test_filler_is_presented_as_tv(calendar_2026):
    """docs/epg.md: filler gets <category>Series</category> and a date-based
    original-air-date episode number (programme start, UTC); never <new/>; keeps the
    channel-name title so it never joins the "Formula 1" series rule."""
    cfg = make_cfg()
    out = render_xmltv(cfg, {"f1": calendar_2026}, datetime(2026, 10, 9, 8, tzinfo=UTC), BASE)
    root = ET.fromstring(out)
    names = {c.get("id"): c.findtext("display-name") for c in root.findall("channel")}
    fillers = [p for p in root.findall("programme") if p.findtext("title") != "Formula 1"]
    assert fillers
    for p in fillers:
        # F1 channels: the channel name; channels without a series: "{name} – Live"
        live = p.get("channel") == "news.pitlane"
        assert p.findtext("title") == names[p.get("channel")] + (" – Live" if live else "")
        assert [c.text for c in p.findall("category")] == ["Series"]
        start = datetime.strptime(p.get("start"), "%Y%m%d%H%M%S %z")
        oad = p.find("episode-num[@system='original-air-date']")
        assert oad is not None and oad.text == start.strftime("%Y-%m-%d %H:%M:%S")
        assert p.find("new") is None
        assert p.find("episode-num[@system='xmltv_ns']") is None
    sessions = [p for p in root.findall("programme") if p.findtext("title") == "Formula 1"]
    assert all(p.find("episode-num[@system='original-air-date']") is None for p in sessions)
    assert all("Series" not in [c.text for c in p.findall("category")] for p in sessions)


def test_filler_blocks_follow_local_time(calendar_2026):
    """Filler blocks start at local midnight + multiples of filler_max; slivers under 30 min merge."""
    from zoneinfo import ZoneInfo

    cairo = ZoneInfo("Africa/Cairo")
    cfg = make_cfg(timezone="Africa/Cairo", filler_max="3h")
    progs = build_programmes(cfg, {"f1": calendar_2026}, datetime(2026, 10, 9, 8, tzinfo=UTC))
    news = progs["news"]
    starts = [p.start.astimezone(cairo) for p in news[1:]]  # the first block starts at the window edge
    assert all(t.minute == 0 and t.hour % 3 == 0 for t in starts)
    assert all(p.start.astimezone(cairo).date() == (p.stop - timedelta(microseconds=1)).astimezone(cairo).date() for p in news)
    for p in progs["f1-main"]:
        if p.is_filler:
            assert p.stop - p.start <= timedelta(hours=3, minutes=30)


def test_filler_text_and_artwork(calendar_2026):
    cfg = make_cfg()
    progs = build_programmes(cfg, {"f1": calendar_2026}, datetime(2026, 10, 9, 8, tzinfo=UTC), BASE)
    f1 = next(p for p in progs["f1-alt"] if p.is_filler)
    assert f1.desc.startswith("Nothing live on F1 Alternate right now.\nComing up at the Singapore Grand Prix: Practice 1 Fri 09 Oct 09:30")
    assert f1.icon == f"{BASE}/static/cards/next/2026-17/1710.png"
    race = next(p for p in progs["f1-main"] if p.sub_title == "Singapore Grand Prix – Race")
    assert race.icon == f"{BASE}/static/cards/2026-17/1750.png"
    news = progs["news"][0]
    assert news.title == "Paddock News – Live" and news.sub_title is None
    assert news.desc == "Live sports on Paddock News. The provider publishes no listings for this channel."
    assert news.icon is None  # no configured logo
    main = next(p for p in progs["f1-main"] if p.is_filler)
    assert main.icon.endswith("/static/cards/next/2026-17/1710.png")


def test_next_up_card(calendar_2026):
    from zoneinfo import ZoneInfo

    from pitlane.replays.titlecard import render_next_card

    ev = calendar_2026.event("2026-17")
    png = render_next_card(ev, ev.sessions[0], ZoneInfo("Africa/Cairo"))
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 5000


def test_post_session_programmes_follow_the_session(calendar_2026):
    """EPG-7 anchor: end: a post-race/post-qualifying show starts where the session's
    guide slot ends, is a new supplementary episode, and never shortens the session."""
    from pitlane.config import ConfigError

    cfg = make_cfg(manual=[
        {"channel": "f1-main", "title": "Post-Race Analysis", "relative_to": "RACE", "anchor": "end", "duration": "60m", "supplementary_index": 2},
        {"channel": "f1-main", "title": "Post-Qualifying Analysis", "relative_to": "QUALI", "anchor": "end", "duration": "45m", "supplementary_index": 1},
    ])  # fmt: skip
    progs = build_programmes(cfg, {"f1": calendar_2026}, datetime(2026, 10, 9, 8, tzinfo=UTC))["f1-main"]
    race = next(p for p in progs if p.sub_title == "Singapore Grand Prix – Race")
    post = next(p for p in progs if p.sub_title == "Singapore Grand Prix – Post-Race Analysis")
    assert race.stop == datetime(2026, 10, 11, 14, 20, tzinfo=UTC)  # 12:00 + 120 + 20, untouched
    assert post.start == race.stop and post.stop - post.start == timedelta(minutes=60)
    assert post.title == "Formula 1" and post.new and post.episode_no == 1751  # round 17: right after the race (1750)
    quali = next(p for p in progs if p.sub_title == "Singapore Grand Prix – Qualifying")
    pq = next(p for p in progs if p.sub_title == "Singapore Grand Prix – Post-Qualifying Analysis")
    assert pq.start == quali.stop and pq.episode_no == 1741  # right after qualifying (1740)
    with pytest.raises(ConfigError):
        make_cfg(manual=[{"channel": "f1-main", "title": "x", "relative_to": "RACE", "anchor": "end", "offset": "-5m", "duration": "30m", "supplementary_index": 3}])


def test_continued_slots_for_a_late_session(calendar_2026):
    """EPG-8: "(continued)" slots follow the session's slot, each a new episode in the
    reserved range, and the post-session show moves behind them."""
    from pitlane.models import continuation_episode_number, continuation_of

    assert [continuation_episode_number(1740, k) for k in (1, 2, 6)] == [1778, 1779, 1783]
    assert continuation_of(1778) == (1740, 1) and continuation_of(1789) == (1750, 6)
    assert continuation_of(1741) is None and continuation_of(1750) is None and continuation_of(1790) is None
    cfg = make_cfg(manual=[
        {"channel": "f1-main", "title": "Post-Qualifying Analysis", "relative_to": "QUALI", "anchor": "end", "duration": "30m", "supplementary_index": 1},
    ])  # fmt: skip
    progs = build_programmes(cfg, {"f1": calendar_2026}, datetime(2026, 10, 9, 8, tzinfo=UTC), overruns={"2026-17-QUALI": 2})["f1-main"]
    quali = next(p for p in progs if p.sub_title == "Singapore Grand Prix – Qualifying")
    c1 = next(p for p in progs if p.sub_title == "Singapore Grand Prix – Qualifying (continued)")
    c2 = next(p for p in progs if p.sub_title == "Singapore Grand Prix – Qualifying (continued 2)")
    pq = next(p for p in progs if p.sub_title == "Singapore Grand Prix – Post-Qualifying Analysis")
    assert (c1.start, c1.stop - c1.start, c1.episode_no, c1.new) == (quali.stop, timedelta(minutes=30), 1778, True)
    assert (c2.start, c2.episode_no) == (c1.stop, 1779)
    assert pq.start == c2.stop


def test_episode_numbers_follow_the_airing_order(calendar_2026):
    """docs/epg.md "Episode numbering": Plex orders a season by episode number, so each
    programme is numbered next to its session: before it below, after it above."""
    from pitlane.config import ConfigError
    from pitlane.models import is_supplementary

    cfg = make_cfg(manual=[
        {"channel": "f1-main", "title": "Post-Race Analysis", "relative_to": "RACE", "anchor": "end", "duration": "30m"},
        {"channel": "f1-main", "title": "Pre-Race Build-Up", "relative_to": "RACE", "offset": "-90m", "duration": "75m"},
        {"channel": "f1-main", "title": "Grid Walk", "relative_to": "RACE", "offset": "-15m", "duration": "15m"},
        {"channel": "f1-main", "title": "Post-Qualifying Analysis", "relative_to": "QUALI", "anchor": "end", "duration": "30m"},
        {"channel": "f1-main", "title": "Chequered Flag", "relative_to": "RACE", "offset": "130m", "duration": "10m"},
    ])  # fmt: skip
    progs = build_programmes(cfg, {"f1": calendar_2026}, datetime(2026, 10, 9, 8, tzinfo=UTC))["f1-main"]
    sg = sorted((p.episode_no, p.sub_title.split(" – ")[-1]) for p in progs if p.episode_no and p.episode_no // 100 == 17)
    assert sg == [
        (1710, "Practice 1"), (1720, "Practice 2"), (1730, "Practice 3"), (1740, "Qualifying"),
        (1741, "Post-Qualifying Analysis"), (1745, "Pre-Race Build-Up"), (1746, "Grid Walk"), (1750, "Race"),
        (1751, "Chequered Flag"), (1752, "Post-Race Analysis"),
    ]  # fmt: skip
    assert [n for n in (1740, 1741, 1745, 1750, 1752, 1778, 1790, 1799) if is_supplementary(n)] == [1741, 1745, 1752, 1790, 1799]
    with pytest.raises(ConfigError):  # only four numbers after a session
        make_cfg(manual=[
            {"channel": "f1-main", "title": f"After {i}", "relative_to": "RACE", "anchor": "end", "offset": f"{i}m", "duration": "5m"}
            for i in range(5)
        ])  # fmt: skip

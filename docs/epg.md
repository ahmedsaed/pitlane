# Calendar and XMLTV Guide

## Calendar source

Pitlane uses the Jolpica F1 API (an Ergast-compatible successor), which is free and public.

| Purpose | Request |
|---|---|
| Season schedule | `GET https://api.jolpi.ca/ergast/f1/{season}/races/?format=json` |
| Race results (spoiler-gated) | `GET https://api.jolpi.ca/ergast/f1/{season}/{round}/results/?format=json` |
| Sprint results | `GET https://api.jolpi.ca/ergast/f1/{season}/{round}/sprint/?format=json` |
| Qualifying results | `GET https://api.jolpi.ca/ergast/f1/{season}/{round}/qualifying/?format=json` |

Races are found at `MRData.RaceTable.Races[]`. The relevant fields for each race are:

```
season, round, raceName, date, time,
Circuit { circuitName, Location { locality, country } },
FirstPractice { date, time }, SecondPractice?, ThirdPractice?,
SprintQualifying? (older seasons: SprintShootout?), Sprint?, Qualifying { date, time }
```

- Times are UTC with a trailing `Z`. If `time` is missing, the session is scheduled as date-only, shown as an all-day placeholder programme and flagged in the UI.
- A weekend is a sprint weekend if `Sprint` is present.
- Rate limits: respect Jolpica's published limits (at the time of writing, a few requests per second and a few hundred per hour, unauthenticated) **[verify]**. Pitlane makes about one schedule request every 6 h, plus results requests only when spoiler mode allows. Responses are cached in `<data_dir>/jolpica/`, and the cache is used as-is when the API is unreachable.

## Normalization

| Jolpica field | Session type | Title | Nominal minutes | Order |
|---|---|---|---|---|
| FirstPractice | FP1 | Practice 1 | 60 | 1 |
| SecondPractice | FP2 | Practice 2 | 60 | 2 |
| ThirdPractice | FP3 | Practice 3 | 60 | 3 |
| SprintQualifying / SprintShootout | SQ | Sprint Qualifying | 45 | 2 |
| Sprint | SPRINT | Sprint | 60 | 3 |
| Qualifying | QUALI | Qualifying | 60 | 4 (normal) / 4 (sprint) |
| race date/time | RACE | Race | 120 | 5 |

"Order" is the session's position within the weekend. On a sprint weekend it is FP1=1, SQ=2, SPRINT=3, QUALI=4, RACE=5. On a normal weekend it is FP1=1, FP2=2, FP3=3, QUALI=4, RACE=5. Durations are configurable per type.

### Episode numbering

`episode_no = round × 100 + order × 10` (Australian GP 2026 race → `150`; Round 16 qualifying → `1640`). Plex orders a season by episode number (not by title or date), so every programme is numbered in airing order, next to the session it belongs to:

| Slot within the round | What | Example (round 17) |
|---|---|---|
| `order × 10` | the session | 1740 Qualifying, 1750 Race |
| `order × 10 + 1 … 4` | programmes after the session (`anchor: end`, or a positive offset) | 1741 Post-Qualifying Analysis, 1751 Post-Race Analysis |
| `order × 10 − 5 … − 1` | programmes before the session (negative offset) | 1745 Pre-Race Build-Up |
| `60 … 89` | "(continued)" slots of a session that runs late (EPG-8) | 1778 Qualifying (continued) |
| `90 … 99` | supplementary files tied to no session (drop folder, downloads) | 1790 |

Programmes on the same side of a session are numbered in airing order (by offset). Until 2026-12-06 the scheme was `round × 100 + order` with supplementary items from `+ 11`, which put every analysis show after the race; the 2026 library was renumbered then.

- Season = the championship year.
- Supplementary items (REP-7) get their number from the table above; `supplementary_index` in older configs is accepted and ignored.
- The same numbering is used in XMLTV, recordings, and the replay library, so DVR recordings land in the same episode slot as replays.

## XMLTV output (`GET /xmltv.xml`)

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE tv SYSTEM "xmltv.dtd">
<tv generator-info-name="Pitlane">
  <channel id="f1-main.pitlane">
    <display-name>F1 Main Feed</display-name>
    <display-name>101</display-name>
    <icon src="BASE/static/logos/f1-main.png"/>
  </channel>

  <programme start="20261011120000 +0000" stop="20261011142000 +0000" channel="f1-main.pitlane">
    <title lang="en">Formula 1</title>
    <sub-title lang="en">Singapore Grand Prix – Race</sub-title>
    <desc lang="en">Round 17 of the 2026 season at Marina Bay Street Circuit, Singapore.</desc>
    <category lang="en">Sports</category>
    <category lang="en">Motorsport</category>
    <episode-num system="xmltv_ns">2025.1749.</episode-num>
    <episode-num system="onscreen">S2026E1750</episode-num>
    <date>20261011</date>
    <new/>
  </programme>
</tv>
```

Rules:

- `xmltv_ns` is zero-based: `season-1 . episode-1 . part`. Example: S2026E1750 → `2025.1749.`.
- `start` = official start − `pre_roll` (default 10 min). `stop` = start + nominal + `post_roll` (default 20 min for RACE, 10 min otherwise).
- When two padded windows on the same channel overlap, the earlier programme's `stop` is cut to the later programme's `start`. Programmes never overlap.
- `<new/>` is set for every session programme, so that "record new episodes only" rules in Plex fire. A single series rule scheduling every session across weekends is **[verified 2026-10-09, real PMS]**. Filler is never marked new.
- Filler: gaps longer than 0 are filled with blocks that start at local midnight (`epg.timezone`) plus whole multiples of `filler_max` (default 6 h), so they line up with the viewer's clock and never cross local midnight. A leading or trailing piece shorter than 30 min joins its neighbour block (unless that would cross local midnight). This fills the guide without flooding Plex with entries.
  - On series channels, filler is titled `{channel name}` with sub-title `Next: {next session title} – {local time}`, a description listing the rest of that weekend's sessions, and a "next up" card as artwork (`/static/cards/next/{event_id}/{episode}.png`).
  - On channels without a series, filler is titled `{channel name} – Live`, with a short description and the channel's configured `logo` (if any) as artwork.
- Session programmes carry their title card as artwork (`/static/cards/{event_id}/{episode}.png`). Manual programmes have none.
- Filler MUST be presented as TV programming, not as a movie. Observed: a filler programme without an episode number is offered by Plex DVR only with **movie** libraries as recording destination **[verified 2026-10-09, real PMS]**. Give filler a `<category>Series</category>` and a date-based episode number `<episode-num system="original-air-date">YYYY-MM-DD HH:MM:SS</episode-num>` (programme start, UTC) **[verify]**: confirm with Plex documentation and the acceptance test that Plex then treats it as an episode. Filler must still never be marked `<new/>`, and must keep its channel-name title so it never joins the `Formula 1` series rule.
- Channel IDs are `{channel_id}.pitlane` and stay stable (LIVE-2).
- Window: `epg.days_back` (default 1) through `epg.days_ahead` (default 14).
- Output is deterministic (sorted by channel, then start time; fixed attribute order), so golden-file tests work.
- `Cache-Control: max-age=900` and an `ETag` header are set. PMS refreshes the guide on its own schedule.

Only channels tagged for a series (config `series: [f1]`) get that series' programmes. Other channels get filler only.

## Manual programmes (EPG-7)

```yaml
epg:
  manual:
    - channel: f1-main
      title: Pre-Race Build-Up       # becomes sub-title; series title stays "Formula 1"
      relative_to: RACE              # anchor session
      offset: -90m
      duration: 75m
                                     # → episode round*100 + 45, just before the race (50)
```

Manual items repeat every weekend because they're anchored to a session type, not a date.

`anchor: end` times `offset` from the end of the session's guide slot (official start + nominal duration + post-roll) instead of its start. Use it for coverage that follows a session, such as the post-race or post-qualifying discussion:

```yaml
epg:
  manual:
    - { channel: f1-main, title: Post-Qualifying Analysis, relative_to: QUALI,  anchor: end, duration: 30m }
    - { channel: f1-main, title: Post-Race Analysis,       relative_to: RACE,   anchor: end, duration: 30m }
    - { channel: f1-main, title: Post-Sprint Analysis,     relative_to: SPRINT, anchor: end, duration: 30m }
```

On a weekend without a sprint the `SPRINT` entry simply produces nothing.

The programme starts exactly where the session's slot ends, so the two recordings are back to back with nothing missed in between. Like every manual item it is a new supplementary episode numbered right after its session (S2026E1851 after the race, S2026E1841 after qualifying), so the single "Formula 1" series rule records it and Plex lists it right after the session. With `anchor: end`, `offset` must be 0 or more: an earlier start would overlap the session, and overlaps are resolved by cutting the earlier programme, which would shorten the session's own recording.

## Sessions that run late (EPG-8)

The calendar only has scheduled times. When a session is delayed (rain, red flags), Plex would stop recording at the end of the guide slot and record the post-session programme over the live action.

While a session is on, Pitlane follows F1 live timing (`livetiming.formula1.com`, SignalR Core websocket, no login; one connection, only from the session's start until it is over). Ten minutes (`lead`) before the session's guide slot ends, if live timing still shows that session (matched by its scheduled start) and it is not over, Pitlane adds a 30-minute (`block`) **"(continued)"** slot right after it, moves the `anchor: end` programmes behind it, and asks Plex to reload the guide (`POST /livetv/dvrs/{id}/reloadGuide` on the DVR whose guide is Pitlane's). It repeats near the end of each new slot, up to `max_blocks` slots.

```yaml
epg:
  overrun:
    enabled: true
    block: 30m        # length of each "(continued)" slot
    lead: 10m         # decide this long before the guide slot ends
    max_blocks: 6     # at most 6 slots (3 h)
```

- **Why separate slots.** Plex does not move the stop of a recording that has already started when the guide changes; it keeps the old end **[observed 2026-11-07, PMS 1.43.5, Brazilian GP qualifying]**. It does schedule slots added a few minutes ahead.
- **When a session is over.** `SessionStatus` `Finalised` or `Ends`; or `Finished`, except in qualifying (and sprint qualifying) before part 3 (`SessionData` `QualifyingPart`). Qualifying shows `Finished` after every part, also while the next part is delayed: on 2026-11-07 Q2 ended under a red flag at 20:05 UTC and Q3 had not started 30 minutes later. `Inactive` (before the start, breaks) and `Aborted` (red flag) mean it is not over.
- **Numbering.** Slot k of the session in position n of its round is episode round × 100 + 60 + (n − 1) × 6 + (k − 1): slots 60 … 89 (S2026E2078 is qualifying's first "(continued)" slot). Like other supplementary items they are new, so the series rule records them.
- **Filing.** A "(continued)" recording is appended to its session's episode (MPEG-TS files concatenate), then Plex re-reads the file (`PUT /library/metadata/{id}/analyze`). Without the session's episode it goes to needs-review.
- **No live timing** (service down, or it shows another session): nothing is added and the schedule applies. If the service starts requiring a login, the feature stops extending, it never breaks recordings.
- A slot that was added is kept even if the session ends early inside it: it still records, and the post-session programme follows it.


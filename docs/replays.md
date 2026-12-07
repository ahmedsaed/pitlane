# Replays

## Sources of replay files

1. **Plex DVR recordings** of Pitlane's own channels. These are the main path. A single "record series" rule on `Formula 1` (EPG-6) records every session automatically.
2. **Drop folder** (`directory` provider): files the operator adds by hand.
3. **Replay providers**: `replay`-capable providers return `ReplayItemSpec`s, which Pitlane downloads (REP-4).

All three end up in an **inbox** folder and go through the same match → file → metadata pipeline.

## Detecting finished files

- Plex DVR writes into a temporary `.grab/` folder and moves the finished recording into the DVR library folder **[verify]**. Pitlane watches that destination folder and ignores `.grab/`.
- For other inboxes, a file is treated as finished when its size and mtime haven't changed for 30 s and no Pitlane download job owns it.
- Ignored files: names starting with `.`, partial download suffixes (`.part`, `.tmp`), and anything under 5 MB.

## Matching (REP-2)

Pitlane tries the steps in order and stops at the first that gives exactly one session:

1. **Episode number.** Read `SxxxxEyyyy` from the filename, or from the container's metadata tags. `S2026E1750` → season 2026, round 17, the race (order 5 × 10; numbering in docs/epg.md).
   - Plex DVR schedules recordings as `Formula 1 - E1730 - Singapore Grand Prix – Sprint`, **without a season** **[verified 2026-10-09, real PMS]** (from PMS's DVR log). Accept `E(\d{3,4})` after the series title as an episode number when the season can be taken unambiguously from the parent folder name (`Season 2026`) or, failing that, from the year of the file's recording start. Otherwise fall through to steps 2 and 3. The final on-disk path Plex DVR uses is still **[verify]** (first real recording).
2. **Filename parsing.** Normalize the name (lowercase, separators → spaces) and extract:
   - season: `\b(19|20)\d{2}\b`
   - round: `\bround\s*(\d{1,2})\b` | `\br(\d{1,2})\b` | `\b(\d{4})x(\d{2})\b` (season×round)
   - event: fuzzy match (token-set ratio ≥ 85) against the season's `raceName`, circuit name, and locality (e.g. "silverstone" → British GP)
   - session: keyword table below
3. **Time.** If the file's recorded start time (container `creation_time`, or mtime as a last resort) falls within a padded session window, that session wins.

| Keywords (any) | Session |
|---|---|
| `fp1`, `practice 1`, `practice one`, `free practice 1` | FP1 |
| `fp2`, `practice 2`, `practice two` | FP2 |
| `fp3`, `practice 3`, `practice three` | FP3 |
| `sprint qualifying`, `sprint shootout`, `sq` | SQ |
| `sprint` (and not one of the above) | SPRINT |
| `qualifying`, `quali` (and not sprint) | QUALI |
| `race`, `grand prix` (and none of the above) | RACE |
| `build up`, `buildup`, `pre race`, `pre qualifying`, `post race`, `analysis`, `notebook`, `show`, `highlights` | SUPP |

Rules:

- If a step yields more than one candidate, it does not match. Pitlane moves on to the next step, and if none match, the file goes to `needs-review` with every candidate listed.
- SUPP items keep their original descriptive title as the episode title and keep the number they were recorded under (next to their session, docs/epg.md); a SUPP file with no number gets the next free one in `round × 100 + 90..99`.
- SUPP items have no fixed target before an index is assigned. If an incoming SUPP file is byte-identical to a SUPP item already filed for the **same event**, that existing path counts as its own target ("already filed", REP-3), not as a `duplicate`.
- A manual assignment in the UI is saved as a rule keyed on the file hash. Re-processing the same file uses the saved assignment.

## Library layout (REP-3)

Plex TV naming, with the season as the year and the episode numbering from `epg.md`:

```
<library_root>/
  Formula 1/
    Season 2026/
      Formula 1 - S2026E0110 - Australian Grand Prix - Practice 1.mkv
      Formula 1 - S2026E0140 - Australian Grand Prix - Qualifying.mkv
      Formula 1 - S2026E0145 - Australian Grand Prix - Pre-Race Build-Up.mkv
      Formula 1 - S2026E0150 - Australian Grand Prix - Race.mkv
```

- The episode number is zero-padded to 4 digits so sorting works. Plex reads `E0150` as episode 150 **[verify]**.
- Filenames are sanitized: `/\:*?"<>|` are removed and whitespace is collapsed.
- The container is kept (`.ts`, `.mkv`, `.mp4`). Optional `remux_to: mkv` runs `ffmpeg -c copy` before filing. This is safe because there is no re-encode.
- `file_mode: move | hardlink | copy` (default `move`; with `hardlink`, the DVR copy stays in place).
- **Idempotency:** if the target exists and its SHA-256 is equal, the source is deleted in `move` mode and the result is "already filed". If the target exists with a different hash, the incoming file goes to `needs-review` with reason `conflict`. Pitlane never overwrites.
- **Split recordings:** Plex ends a recording early when it restarts or its tuner stream drops, then records the rest of the guide slot as a second file with the same episode number **[observed 2026-11-08: Watchtower updated Plex mid-race; 2026-10-30: Mexico City Practice 2]**. When the episode already filed and the new file both ended inside the session's guide slot (plus any "(continued)" slots, ±15 min), the new file is appended to the episode instead of going to review: the pieces are read as one stream and copied into a new file with continuous timestamps (otherwise players show only the last piece's length), checked against the pieces' total length, then swapped in. The same episode recorded on another day is still a `conflict`. Supplementary programmes (post-race shows and the like) have no session slot: their later part is joined when it ended within 4 hours after the episode was filed. A new piece is always joined onto the episode's **last** part.
- **Parts in different codecs** (the provider changed format and the relay restarted the stream, LIVE-14) are never joined into one file: one file mixing codecs is what players and Plex fail on. The episode is kept as **part files** instead: the episode file is renamed to `… - pt1.ts` and the piece is filed as `… - pt2.ts` (then `pt3`, … on further changes). Plex stacks part files into one episode and plays them in order, each in its own format and quality **[verified 2026-12-04: one item, one version, two parts]**. Renaming part 1 makes Plex see a new item, so the title, summary and title card are applied again and every part's row follows the new key. An earlier version converted the shorter part to the longer part's codecs instead; for 36 min of 4K HDR that took 1 h 40 min at full CPU and gave a worse file (2026-12-04).
- **Pitlane tracks every part** (one `library_items` row per file, same episode and Plex key): a later recording of the episode finds its last part (the plain file name is gone), spoiler reveal runs once per Plex item, and retention deletes the Plex item once (Plex removes every part file with it) and then all the episode's rows.
- **Duplicates elsewhere in the library:** if a file with the same SHA-256 is already filed under a *different* target path, the incoming file MUST NOT be deleted. It goes to `needs-review` with reason `duplicate` and the existing path listed as the candidate. Pitlane only deletes an incoming file in the exact-target case above. Matching always runs first, and log lines name the episode the incoming file matched, not the episode of the existing file.

Alternative for REP-7 (`supplementary_mode: extras`): supplementary items go to `Season 2026/Extras/<title>.mkv` as Plex local extras **[verify]**.

## Plex metadata (REP-5)

The library MUST use the local-only **Personal Media Shows** agent; an online agent renames the show after an unrelated online match (**[verified 2026-10-09, real PMS]**). Pitlane sets the rest through the PMS HTTP API with `X-Plex-Token`.

1. Targeted scan: `GET /library/sections/{section_id}/refresh?path={url-encoded folder}`
2. Poll `GET /library/sections/{section_id}/all?type=4&episode.index={n}&season.index={year}`, or search by file path through `/library/metadata/{showKey}/allLeaves`, until the item appears (timeout 5 min, backoff).
3. Write the metadata: `PUT /library/sections/{section_id}/all?type=4&id={ratingKey}&title.value=…&title.locked=1&summary.value=…&summary.locked=1&originallyAvailableAt.value=YYYY-MM-DD&originallyAvailableAt.locked=1`
4. Episode thumbnail (optional): `POST /library/metadata/{ratingKey}/posters` with the generated title card (see below) **as the request body** (`Content-Type: image/png`). Passing the card's address as `?url=` stopped working with PMS 1.43.5: Plex answers 502 at once for an image on a local address, while an upload is accepted and becomes the selected `upload://` poster **[verified 2026-10-26, PMS 1.43.5]**. A season poster given as a URL in the config is downloaded by Pitlane and uploaded the same way.
   - PMS discards an upload made while it is still processing a newly added item; its own generated thumbnail then wins. Observed: the card was fetched and the POST returned 200, but the card was not kept; the same upload a few minutes later was kept and selected **[verified 2026-10-09, real PMS]**.
   - Pitlane MUST therefore verify: after uploading, `GET /library/metadata/{ratingKey}/posters` and check that an entry whose key refers to an `upload://` poster is `selected`. Real PMS returns the key with the poster URI **URL-encoded** in a `url` query parameter, e.g. `/library/metadata/5655/file?url=upload%3A%2F%2Fposters%2F…`, and `selected` as a JSON boolean **[verified 2026-10-09, real PMS]**. Decode the key (or its `url` parameter) before checking; a check on the literal text `upload://` never matches real PMS. If not, retry the upload with backoff (30 s, 60 s, 120 s, 240 s; give up after ~10 min), then log a warning. Log success too.
   - The card URL is fetched by PMS from `server.advertised_url`, so `/static/cards/…` MUST stay reachable without the dashboard password (cards are spoiler-safe by design).
5. Show and season (once): title `Formula 1`, season titles `2026 Season`, season poster from config.

Confirm all PMS endpoints against current Plex documentation, and keep them behind one `PlexClient` class so they're easy to change **[verify]**.

### Title cards

Pitlane renders a 1280×720 PNG per session (event name, session, circuit, date, round badge) using a template and a bundled font. Cards carry no results, so they're spoiler-safe.

## Spoiler mode (REP-6)

- Default summary (spoiler-safe): `Round 17 · Marina Bay Street Circuit, Singapore · Sunday 11 October 2026`.
- Every 10 min, Pitlane reads `viewCount` for filed items from PMS for `plex.spoiler_user` (via that user's token, or the server owner's if unset).
- Once an item is watched and `spoiler.reveal_after_watch: true`, Pitlane fetches the matching results from Jolpica and appends the top 3 (plus pole for QUALI or SQ) to the summary. It never changes the title.
- Spoiler mode also hides results in Pitlane's own UI unless the viewer toggles it off for the page.
- Results are never written into thumbnails.

## Downloads from replay providers (REP-4)

- The queue key is `(event_id, session_type, provider_item_id)`. Done or in-progress keys are skipped.
- `ffmpeg -i <input> -c copy -f mpegts <inbox>/.dl/<key>.ts.part`. On success, the file is renamed into the inbox. On failure, the job retries 3 times with backoff and then stays `failed` (visible in the UI, can be retried by hand).
- `downloads.concurrency` defaults to 1. `downloads.window` MAY limit downloads to certain hours.
- If a library item for the same session already exists, the download is skipped unless `prefer_provider_over_dvr: true`.

## Retention (REP-8)

```yaml
retention:
  enabled: false
  dry_run: true
  keep:            # seasons to keep per session type; "all" = forever
    RACE: all
    QUALI: all
    SPRINT: all
    SQ: 2
    FP1: 1
    FP2: 1
    FP3: 1
    SUPP: 1
  max_age:         # also delete items filed longer ago than this
    FP1: 30d
    SUPP: 30d
```

Retention runs at start-up and every 6 hours. Age is counted from when the item was filed (`library_items.filed_at`). `SUPP` covers every supplementary item, including the post-session programmes.

Deletion goes through PMS (`DELETE /library/metadata/{ratingKey}`, when "allow media deletion" is enabled in Plex) so the library stays consistent. Dry-run logs what would be deleted and shows the list in the UI.

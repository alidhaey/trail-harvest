# History

> English translation of [HISTORIAL.md](HISTORIAL.md). The Spanish version
> is the reference: if they differ, it is the one that is up to date.

Closed entries of [TODO-en.md](../TODO-en.md): implemented, split and
discarded, with their date, branch and commit, and the reason for the
discarded ones. What the application does today, in short:
[ROADMAP-en.md](../ROADMAP-en.md).

- They are **in the order in which they were closed**, not by number.
- They were moved as they were from `TODO-en.md` on 2026-12-23 (F-045); only
  the heading of each entry went up one level. Since then, every entry that
  is closed is added at the end of its section.
- Nothing is deleted or rewritten: a closed entry does not change meaning,
  and its number is not reused. If something comes back, it is a new entry
  with `Origin: F-…`.

## Features and ideas

### F-001 · Garmin Connect activity collector
- Status: implemented · Created: 2026-12-12 · Origin: initial request
- Closed: 2026-12-12 · Branch: `main` · Commit: `938fbed`

`sync` CLI with dry-run, `--limit`, `--since/--until`, `--full`, pauses,
batches and formats; SSO login + MFA; two-phase sync with a queue;
resumable backfill; versioned SQLite index; atomic writes; lock; tests
without network.

### F-002 · Authentication with the Garmin Personal API key
- Status: implemented · Created: 2026-12-12 · Origin: conversation
- Closed: 2026-12-12 · Branch: `main` · Commit: `938fbed`

`api-key` subcommand, cached 24 h token (0600), `--auth auto|api-key|login`.

### F-003 · Documentation by scenario and for development
- Status: implemented · Created: 2026-12-12 · Origin: conversation
- Closed: 2026-12-12 · Branch: `main` · Commit: `161a7c7`

README with the usage guide by scenario (first use, full sync, later runs)
and `docs/DESARROLLO.md`.

### F-004 · Adaptive pace
- Status: implemented · Created: 2026-12-12 · Origin: conversation (slow full sync)
- Closed: 2026-12-12 · Branch: `main` · Commit: `017094b`

Faster base pace (~350–400 activities/h versus ~70), a factor that doubles
on a 429 and recovers after streaks without blocks, cooldowns and
persistence of the pace in `sync_state`.

### F-005 · Collect more sources: Strava and chess games
- Status: split → F-006, F-007, F-008, F-009, F-010, F-011, F-012, F-013, F-014, F-015
- Created: 2026-12-12 · Origin: conversation
- Closed: 2026-12-12

Original idea: besides Garmin, collect the Strava activities and all games
from Lichess, Chess.com and FICS.

### F-013 · Strava collector (API only)
- Status: implemented · Created: 2026-12-12 · Origin: F-005
- Closed: 2026-12-12 · Branch: `feature/F-013-strava` · Commits: `cf9a50c`, `3962f0b`
- It was implemented without waiting for F-006 (the orchestration was
  copied from Garmin and will be unified later) and includes the Strava →
  Garmin part of F-014.

Context: Strava is fed from Garmin today (duplicates). Polar was used
before, and its activities reached Strava through a third-party app, and
there may be old activities recorded directly in Strava. The value is in
**the history from before Garmin**.

Decision: **API only**, without the account's ZIP export.

Limitations (the subscription changes nothing): the API **does not provide
the original file**; it provides summary, detail, *streams* and laps.
Whatever is exclusive to the FIT is lost (R-R/HRV, running dynamics…). The
website's "original export" uses the browser session: do not use it.

- [x] OAuth2: app at strava.com/settings/api (icon: `assets/icon.png`;
      Authorization Callback Domain: `localhost`; Client ID 106604) and
      `strava auth` subcommand (browser, once). Refresh token with 600
      permissions; the access token (6 h) renews itself.
- [x] Full listing (200 per page), with a `before` cursor.
- [x] Detect duplicates **before** downloading: by `external_id` (uploads
      from Garmin usually carry its identifier) or by start time (±1 min)
      and duration (±5 %). Garmin ones are only linked.
- [x] Only for exclusive ones: detail, *streams* and laps (~3 requests
      each) → `summary.json`, `streams.json`, `laps.json`. Optional:
      `activity.gpx` generated from the *streams*.
- [x] Classify the probable origin (garmin / polar / runtastic / strava /
      manual) in the `activities.origin` column (schema v2).
- [x] Budget: read `X-ReadRateLimit-*`, wait for the next 15-min window and
      stop with `daily_limit` (code 75) when the day runs out.
- [x] Re-check duplicates before downloading (Garmin may fetch the activity
      after the listing).
- [x] Documentation by scenario (README) and for development
      (DESARROLLO.md).
- [x] First real authorization and sync: athlete 33652708; 1200 activities
      → 864 linked to Garmin (544 by `external_id`, 320 by time) and 336
      exclusive (2017–2019: Polar and a few from Runtastic). The duplicate
      rules were adjusted with the real cases (`3962f0b`).
- Automatic runs move to F-023 (systemd timer, not cron).
- Pending on data (not code): link the 2 legs of the 2019-07-21 multisport
  activity that were downloaded before the fix (see F-025). Done by hand on
  2026-12-12.
- The full sync finished on 2026-12-12: 336/336 exclusive activities
  downloaded in 1 h 37 min, without failures, within one day's budget.
- [x] Limits verified on the app page (2026-12-12): overall 200
      requests/15 min and 2,000/day; **read 100/15 min and 1,000/day**
      (everything the collector does is reads). The 15-min counter resets on
      the quarter hours and the daily one at midnight UTC. With ~3 reads per
      exclusive activity that gives ≈ 30 activities every 15 min and ≈ 300
      per day, minus the listing pages (200 activities per page). Read the
      `X-ReadRateLimit-Limit/Usage` headers to slow down before the 429.

### F-023 · Automatic run at boot (systemd user timer)
- Status: implemented · Created: 2026-12-12 · Origin: conversation (replaces cron)
- Closed: 2026-12-12 · Branch: `feature/F-023-arranque-systemd` · Commit: `7ec23c0`

The PC is not on at fixed times: instead of cron, run the sync once, 5
minutes after booting.
- [x] `deploy/systemd/trail-harvest.service` (oneshot): Garmin and then
      Strava (so that Strava finds what Garmin has just fetched), without
      `--limit` and with `--max-cooldowns 0`. Each step with a `-` prefix so
      that one failing does not prevent the other.
- [x] `deploy/systemd/trail-harvest.timer` with `OnStartupSec=5min`.
- [x] Decide on *linger* (`loginctl enable-linger`): without it, it counts
      from login; with it, from boot. **Enabled** (2026-12-12), because "5
      minutes after boot" was requested.
- [x] Installation instructions in the README (instead of the cron
      examples) and how to see the result (`journalctl --user -u
      trail-harvest`).
- [x] Installed (links in `~/.config/systemd/user/`) and tested by hand with
      `systemctl --user start`: Garmin and Strava finish with code 0 without
      a terminal (2026-12-12).
- [x] Check after a real boot that it runs after 5 minutes (`journalctl
      --user -u trail-harvest -b`): boot at 23:05:22, run at 23:11:00
      (systemd groups timers with up to 1 min of slack); Garmin and Strava
      finished with code 0.
- [x] Remove the commented-out cron line from the crontab (2026-12-12).

### F-006 · Common base for several collectors
- Status: implemented · Created: 2026-12-12 · Origin: F-005
- Closed: 2026-12-12 · Branch: `feature/F-006-base-comun` · Commit: `39f9c23`

Extract the shared "runner" to `common/`: lock, `sync_runs`, classification
of the stop, exit codes, summary, `RetryingCaller` and adaptive pace. Each
collector only implements its own logic (listing and fetching data).
- [x] Garmin does not change behaviour: its tests are the safety net.
- [x] `common/runner.py`: `Collector` class with hooks and `run()`; Garmin
      and Strava use it. 117 unchanged tests + 9 new ones
      (`test_runner.py`).
- [x] Test with real data (`--dry-run` of both, 2026-12-12): Garmin and
      Strava finish with code 0, with nothing new and without writing to the
      database.
- Prerequisite for F-010, F-011 and F-012. F-013 (Strava) was done earlier
  with a copy of Garmin's orchestration: F-006 unifies them.

### F-009 · Data model for chess games
- Status: implemented · Created: 2026-12-12 · Origin: F-005
- Closed: 2026-12-13 · Branch: `feature/F-009-esquema-ajedrez` · Commit: `545a7a6`

- [x] Schema migration to **v3** (v2 is already used by Strava) with the
      `chess_games` table: `source (lichess|chesscom|fics), game_id, account,
      played_at_utc, white, black, my_color, result, my_result
      (win|draw|loss), speed/time_control, rated, variant, eco, opening,
      my_rating, opp_rating, url, pgn, raw_json`, with PK
      `(source, game_id)`. It shares `sync_runs` and `sync_state`.
- [x] Raw data on disk, as it arrives:
      `chess/<platform>/<user>/YYYY/MM.<ext>`.
- [x] Sync by cursor in `sync_state`, idempotent by `(source, game_id)`. The
      two-phase queue is not needed: the listing already contains the whole
      game.
- [x] Document `chess_games` in the README's data contract.
- Done in F-009: v3 migration, `db.ChessGameRecord`, `insert_chess_games`
  (idempotent, `ON CONFLICT DO NOTHING`), `known_game_ids` and
  `common/chess.py` (own colour and result, `raw_rel_path` with the UTC
  month, `merge_ndjson`). Added the `raw_path` column. The cursor in
  `sync_state` and writing to disk will be used by each collector (F-010,
  F-011).
- Decided: no end time or duration (they do not exist for old games).

### F-010 · Lichess collector
- Status: implemented · Created: 2026-12-12 · Origin: F-005 · Depends on: F-006, F-009
- Closed: 2026-12-13 · Branch: `feature/F-010-lichess` · Commit: `c8fa42a`

- API: `GET /api/games/user/{user}` returns an NDJSON *stream* with
  `since`/`until` (ms); options for clocks, openings and evaluations.
- Cursor `last_game_ts`. One request at a time; on a 429, wait 1 min.
- [x] Personal token (https://lichess.org/account/oauth/token):
  - created **without scopes** (not needed to export your own games, and if
    it leaks it does not allow doing anything);
  - `lichess token` subcommand: asks for it without echoing it, validates it
    with `GET /api/account` (which also gives the user) and saves it with
    600 permissions in `~/.config/trail-harvest/lichess-token`, or takes it
    from `LICHESS_API_TOKEN`; never as a CLI argument;
  - `Authorization: Bearer`; without a token it works in anonymous mode,
    more slowly;
  - token rejected → code 3;
  - add the `lip_` prefix to the log redaction filter.
- [x] Verify the export limits with and without a token (around 20 games/s
      anonymous and 60/s with a token when downloading your own). OpenAPI
      spec: 25/s anonymous, 30/s with a token and 60/s with a token
      downloading your own; one request at a time; 429 → wait 1 min.
      Measured with a token: 877 games in 22 s, pauses included. Without a
      token it has not been tested with real data (the code is the same,
      without the header).
- [x] Collector (`collectors/lichess/`): export in batches of 300 with a
      commit per batch; cursor `cursor_ms:<account>` limited by the oldest
      game in progress (correspondence, decision 2026-12-13); warning if the
      profile's `count.all` does not match the database; `--user`,
      `--limit`, `--full`, `--dry-run`. Documented in README and DESARROLLO.
      24 tests.
- [x] Test with the real account (2026-12-13): dry-run and sync with a
      token, 877 games (2021-05 to 2026-12) in 3 batches and 22 s, 11 NDJSON
      files; `count.all` = 877, an exact match (no games in progress or
      imported, so it is not yet known whether it counts them). Second sync:
      0 new, 1 s, files untouched. The token does not appear in the log.
- [x] Added to the systemd service (third `ExecStart`, after Strava;
      decision 2026-12-13).

### F-011 · Chess.com collector
- Status: implemented · Created: 2026-12-12 · Origin: F-005 · Depends on: F-006, F-009
- Closed: 2026-12-13 · Branch: `feature/F-011-chesscom` · Commit: `3e32954`

- Public *Published-Data* API, no authentication:
  `/pub/player/{user}/games/archives` → months;
  `/pub/player/{user}/games/{YYYY}/{MM}` → JSON with PGN.
- Cursor `last_archive_month`: closed months do not change; only the
  current month is requested again.
- Requests always in series (in parallel it answers 429). Generic
  User-Agent, without personal data.
- Decided when starting (2026-12-13):
  - [x] Username: `chesscom user` subcommand that validates it with
        Chess.com and saves it in `~/.config/trail-harvest/chesscom-user`
        (600), like the other collectors' tokens; also `CHESSCOM_USERNAME`
        and `--user`. Never in the repo (the systemd service has no
        `--user`).
  - [x] Raw file per month of the game's **end** (that of the Chess.com
        archive), not its start: fix README and `common/chess.py`.
  - [x] When the month changes, request the previous one one last time.
        Chess.com refreshes the data every 12–24 h: a month is considered
        closed when 2 days have passed since it ended.
  - [x] Rewrite the month's file only if the response has changed.
  - [x] Correspondence: there is no gap, because the archive only contains
        finished games and by month of end.
- Real test (2026-12-13): 743 games (2021/04–2026/12) in 21 months, 1 min;
  `/stats` count 742 = rated games in the database (it does not count
  unrated ones). Second sync: 1 month requested, 0 new, no file rewritten.
  Added to the systemd service, after Lichess.

### F-007 · Configuration file and `sync --all`
- Status: split → F-026, F-027
- Created: 2026-12-12 · Origin: F-005
- Closed: 2026-12-13

- [ ] `~/.config/trail-harvest/config.toml`, read with `tomllib` (standard
      library): `data_dir`, and one section per source with its accounts
      (`[chess.lichess] accounts = [...]`, etc.). Secrets go separately,
      with 600 permissions, never in the TOML.
- [ ] `python -m trail_harvest sync --all`: launches each configured
      collector with its own pace (Garmin before Strava). The systemd
      service (F-023, `deploy/systemd/trail-harvest.service`) moves to a
      single `ExecStart` with `sync --all` instead of one per collector,
      while keeping one failing from preventing the others.

When starting it (2026-12-13) it was decided **not to put accounts in the
TOML**: since F-010 and F-011 each collector knows the account from its
saved token or username, and none of them syncs several accounts in one run.
The rest moves to F-026; several accounts per platform, to F-027.

### F-026 · Configuration file and `sync --all`
- Status: implemented · Created: 2026-12-13 · Origin: F-007
- Closed: 2026-12-13 · Branch: `feature/F-026-config-sync-all` · Commit: `a213cdf`

- [x] `~/.config/trail-harvest/config.toml` (or `--config`), read with
      `tomllib`: `data_dir`, `sources` (which collectors and in what order)
      and an optional section per source with the options of its `sync`
      (`[garmin] formats = [...]`). **No accounts**: each collector uses the
      one from its saved token or username. **No secrets**: they stay
      separate, 0600.
- [x] `python -m trail_harvest sync --all`: launches each collector in
      `sources` in order (Garmin before Strava), each with its pace, its
      lock and its log. One failing does not prevent the others.
- [x] The systemd service (F-023) moves to a single `ExecStart` with
      `sync --all`.
- Decided when starting (2026-12-13): the service without `-` (option B): if
  a source fails, it ends up `failed`; `sync --all` returns the first
  non-zero code. Also `sync SOURCE…` and its own log `logs/all-*.log`.

### F-015 · Import the Polar history
- Status: discarded · Created: 2026-12-12 · Origin: F-005
- Closed: 2026-12-13
- Reason: the user cancelled their Polar account; there is no longer an
  account to export from.

First **check whether the Polar Flow account still exists** and whether it
allows exporting the data. It would have the original recordings, better
than the copies that reached Strava through third parties.

### F-021 · Import the Runtastic (adidas Running) history
- Status: discarded · Created: 2026-12-12 · Origin: F-020
- Closed: 2026-12-13
- Reason: Runtastic (adidas Running) shut down the service. Those activities
  only remain as GPX files imported into Garmin (F-020).

In 2015–2017 the Runtastic app (later adidas Running) was used. Those
activities are in Garmin only as imported GPX files (F-020).
- [ ] Check whether the Runtastic / adidas Running account still exists and
      whether it allows exporting the data (format, what it includes: heart
      rate, laps…).
- If it exists, the original export could have more data than Garmin's GPX
  files. They would be linked with the Garmin copies (and Strava ones, if
  they got there) through F-014.

### F-024 · Links between other sources and duplicates within one source
- Status: split → F-028
- Created: 2026-12-12 · Origin: F-014
- Closed: 2026-12-13

`activity_links` already exists (schema v2) and Strava links to Garmin.
Missing:
- [ ] Other pairs: Polar ↔ Strava (F-015), Runtastic ↔ Garmin/Strava
      (F-021).
- [ ] Duplicates within one source (the same activity uploaded twice).

With F-015 (Polar) and F-021 (Runtastic) discarded on 2026-12-13, the other
pairs no longer make sense: those sources will not exist. Duplicates within
one source move to F-028.

### F-008 · Rename the project
- Status: discarded · Created: 2026-12-12 · Origin: F-005
- Closed: 2026-12-13
- Reason: the user prefers to keep `trail-harvest`. Besides, the data folder
  and `trail-harvest.db` are part of the contract read by the other app.

`trail-harvest` suggests sport only; with chess a more general name might
be better. It affects the package, the repo and the database
(`trail-harvest.db`).

### F-012 · FICS collector
- Status: split → F-029, F-030
- Created: 2026-12-12 · Origin: F-005
- Closed: 2026-12-13

It has no REST API. The server only keeps the latest games (`history` over
telnet); the history seems to be on ficsgames.org (PGN per player and year).
**Verify** what it allows, in what format and with what limits before
refining.

- 2026-12-13: ficsgames.org **down**. Over https it does not connect (3
  attempts, up to 45 s); over http it only answers with a 301 redirect to
  https. The game server (`freechess.org:5000`) does accept connections;
  the `www.freechess.org` website does not respond either. Blocked until it
  comes back.
- 2026-12-13: ficsgames.org was responding normally at least until
  2026-08-12 (archive.org copies). It is maintained by volunteers: seberg
  (author of GameBot) and Ludens (who runs it); contact on its *About* page:
  fics.ludens@gmail.com, or `message` to seberg/Ludens on FICS.
- 2026-12-13: **alternative without the website: GameBot**, on the server
  itself (`freechess.org:5000`, telnet), which also answers guests. It keeps
  all games since 2008 (except bughouse and those against guests);
  268,902,702 in total. Tested as a guest:
  - `tell GameBot history PLAYER -bot`: 20 games per batch, from the most
    recent backwards, one per line (`<gb> id:white:black:elo_w:elo_b:
    result:variant:rated:time:increment:end:ECO:averages:epoch`), and
    `<gb> MoreGamesExist` / `NoMoreGames` at the end. `tell GameBot next`
    gives the next batch; `-d <yyyy-mm-dd` jumps back; filters `-v`,
    `-r/-u`, `-o`…
  - `tell GameBot examine N` (or `examine -bot ID`) loads the game in
    examine mode; then `forward 999` and `moves` give the list of moves in
    SAN (wait a few seconds for GameBot to finish loading it).
  - Limitations: it does not give PGN (it has to be built); in the examine
    copy the per-move times come out as 0:00; several commands per game;
    GameBot blocks for a while anyone making slow queries; text over telnet
    mixed with server messages (disable `seek`, `shout`, `pin`, `gin`).
  - The server's history (`history`) only keeps the ~10 latest games; the
    `journal`, 26 slots saved by hand.
- 2026-12-13, test with the user's account (as a guest, saving nothing):
  - **Pagination:** `history PLAYER -bot` and then **`next -bot`** (without
    `-bot`, `next` answers in the human format, without id). Each
    `next -bot` gives the previous 20, with new ids, until `NoMoreGames`.
    Each query takes less than 1 s.
  - **`-d` is no good for pagination:** it ignores the time and only filters
    by day. A day with more than 20 games leaves the query stuck (real loop
    on 2026-12-13: 2016-11-27 has more than 20). If needed, it can be split
    with `-w`/`-b`, `-result` or `-ply`.
  - **Count for checking:** `finger PLAYER` gives rated games by time control
    (blitz 680/407/65 = 1152, lightning 3). GameBot also keeps unrated ones.
  - Before the loop, 483 games came out (blitz 5+5, from 2026-03 to
    2016-11-27); there are older ones (best elo in 2015).

Refined on 2026-12-13: the history is taken from GameBot (F-029); the
per-move times, which GameBot does not provide, are left for F-030.

### F-014 · Links between activity sources
- Status: split · Created: 2026-12-12 · Origin: F-005
- Closed: 2026-12-12 · Branch: `feature/F-013-strava` · → F-013, F-024, F-025

An `activity_links` table pairing the same activity in different sources
(Garmin ↔ Strava, Polar ↔ Strava) and detecting duplicates within one
source. It lets the app show a single "timeline", prioritising the most
original data.
- [x] `activity_links` table (schema v2) with `method` (`external_id`,
      `start_time`, `manual`) and FKs to both activities.
- [x] Strava → Garmin links (created by the Strava collector).
- What is missing continues in F-024 (other pairs and duplicates within one
  source) and F-025 (relinking).

### F-020 · Extract the original GPX/TCX when the zip has no FIT
- Status: implemented · Created: 2026-12-12 · Origin: first full sync (2026-12-12)
- Closed: 2026-12-13 · Branch: `feature/F-020-original-gpx-tcx` · Commit: `cc68684`

Observed in the first sync: the oldest activities (August 2015 – February
2017, 58: 57 cycling and 1 running) have no FIT. Their `original.zip`
contains a single `<id>_ACTIVITY.gpx`. They were imported into Garmin
Connect years later (identifiers `7258…`, no associated device). From their
`creator="Runtastic: …"` and their names (`runtastic_YYYYMMDD_HHMM`), **they
are recordings from the Runtastic app**, confirmed by the user (see F-021).
Today only the zip is saved, so the app would have to unzip it.

- [x] If the zip contains a single `.gpx` or `.tcx` file, extract it as
      `original.gpx` / `original.tcx`, as is already done with
      `original.fit`.
- [x] Record it in `files` with the format `original_gpx` / `original_tcx`.
- [x] Reprocess **locally** the activities already downloaded (a subcommand
      or maintenance step that goes through the `original.zip` files without
      a FIT), without requesting anything from Garmin again.
- [x] Update the layout and the list of `files` formats in the README's data
      contract.
- Done: `extract-originals` subcommand (`--dry-run`; idempotent; same lock
  as `sync`; checks the zip's sha256). Also, if Garmin returns a loose
  GPX/TCX (without a zip), it is saved as `original.gpx`/`.tcx`, just like a
  loose FIT. Tests without network in `test_download.py` and
  `test_extract_originals.py`.
- Applied to the real data (2026-12-13), after copying the database
  (`trail-harvest.db.bak-f020-2026-12-13`): 58 `original.gpx` extracted, 0
  failed; a second dry-run finds nothing more.
- Related: F-018 (generate GPX/GeoJSON from the FIT).

### F-025 · Relink activities already downloaded
- Status: implemented · Created: 2026-12-12 · Origin: F-014
- Closed: 2026-12-13 · Branch: `feature/F-025-strava-relink` · Commit: `79a4baa`

Today duplicates are looked for when listing and right before downloading.
If the rules improve or Garmin fetches the activity later, an exclusive
activity that has already been downloaded stays unlinked.
- [x] Subcommand (e.g. `strava relink`) that goes over the downloaded
      exclusive activities against Garmin and creates the links, keeping the
      files.
- Real case: the 2 legs of the 2019-07-21 multisport activity (Strava
  2549888466 and 2549888405 → Garmin 3866640556). Linked by hand in the
  database on 2026-12-12 (`external_id`, keeping their files); the
  subcommand is still needed for future cases.
- Done: `strava relink --data-dir … [--dry-run]`, locally and without
  requesting anything from Strava. Same rules as `sync`
  (`find_garmin_duplicate`), with the saved detail (`device_name`) in
  addition to the summary. It only adds the `activity_links` row; it keeps
  files, `local_path` and status. Idempotent; Strava lock. Contract: a
  duplicate linked after being downloaded keeps its folder (README). Tests
  without network in `test_strava_relink.py`.
- Dry-run with the real data (2026-12-13): 334 exclusive activities checked,
  0 new links. None of them has a Garmin activity within 1 h (332 from
  Polar, 2017-02 – 2019-05, and 2 from Runtastic, 2018-09-10): there are no
  borderline cases for the rules.

### F-019 · Portable lock
- Status: discarded · Created: 2026-12-12 · Origin: F-001
- Closed: 2026-12-13
- Reason: the solution is designed for Linux (systemd timer, 0600/0700
  permissions, atomic writes with directory fsync, SIGTERM) and also works
  on macOS. Portability to Windows is not a goal and would require much more
  than changing the lock.

The lock uses `fcntl`: it only works on Linux/macOS.

### F-017 · Tune the pace with real data
- Status: discarded · Created: 2026-12-12 · Origin: F-004
- Closed: 2026-12-13
- Reason: no blocks during the full load (Garmin: 826 activities in 2 h
  7 min, ≈ 390/h; Strava: 336, limited only by its 15-min budget, no 429)
  or in later runs; factor ×1 for all sources. There is no data to tune
  with and only incremental runs are left. If blocks appear, a bug will be
  opened with the log.

Garmin does not publish limits. With logs from real runs (blocks and
factor), tune the base pace or `speedup_after`.

### F-027 · Several accounts per platform
- Status: discarded · Created: 2026-12-13 · Origin: F-007
- Closed: 2026-12-13
- Reason: it is a personal system and the user does not have several
  accounts on any source. The layout (`chess/<platform>/<account>/`) and
  `chess_games.account` would already allow it if it were ever needed.

Sync more than one account on the same platform (e.g. two Chess.com users).
Today each collector uses a single account, the one from the saved token or
username. The layout (`chess/<platform>/<account>/`) and
`chess_games.account` already allow it; what is missing is storing several
credentials and going through them.

### F-028 · Duplicates within one source
- Status: discarded · Created: 2026-12-13 · Origin: F-024
- Closed: 2026-12-13
- Reason: the real data was reviewed (868 Garmin activities and 1200 Strava
  ones): no duplicates within one source. Activities close together are
  consecutive (strength warm-up + indoor cycling; false start + ride, in
  Runtastic) and those with the same duration and distance on the same day
  are out-and-back trips. If one appears, it is linked by hand in
  `activity_links` or a new entry is opened with the case.

The same activity uploaded twice to one source (e.g. two copies in Strava or
in Garmin). `activity_links` (schema v2) already allows linking them; what
is missing is detecting them and deciding the rules (start time, duration,
distance).

### F-016 · Verify GPX/TCX with the Garmin Personal API
- Status: implemented · Created: 2026-12-12 · Origin: F-002
- Closed: 2026-12-13 · Branch: `feature/F-016-gpx-tcx-personal-api` · Commit: `aa192d6`

The Personal API only documents the original; GPX and TCX are attempted
through the export routes. Check with the real API and adjust the
documentation. (Not urgent: the FIT files already contain the full track;
see F-018.)
- Result (2026-12-13): the first real test (2026-12-12) was not valid: the 2
  activities were indoor cycling, without GPS. Repeated with one with GPS
  (24046110022, 24 km mountain biking): GPX and TCX → **404** (not 403).
  With the Personal API there is no GPX/TCX from Garmin; the track is in the
  FIT (F-018). Documented in README and DESARROLLO; no code changes.

### F-029 · FICS collector through GameBot
- Status: split → F-031, F-032 · Created: 2026-12-13 · Origin: F-012
- Closed: 2026-12-14
- Reason: ficsgames.org is responding again (2026-12-13) and provides, per
  player and year, the PGN with the per-move times. The website becomes the
  main source (F-031) and GameBot stays only as a fallback when the website
  does not respond (F-032). The email to Ludens is no longer blocking: see
  F-030.
- On hold since 2026-12-13: waiting for Ludens' reply (see F-030).

Fetch **all** your own FICS games without depending on ficsgames.org,
through GameBot on the game server (`freechess.org:5000`, telnet, as a
guest: no password). API details in F-012.

- [ ] Username: `fics user` subcommand, as in Chess.com
      (`~/.config/trail-harvest/fics-user`, 0600; never in the repo).
- [ ] Telnet client: log in as a guest, silence `seek`/`shout`/`cshout`/
      `pin`/`gin`, read GameBot's answers (`:`, `<gb>`) separating them from
      the server messages. Its own protocol so it can be tested with fake
      transcripts, without network.
- [ ] Listing: `history <account> -bot` + `next -bot` (from most recent to
      oldest) until `NoMoreGames` or until the first game already saved.
      Never `-d` for pagination.
- [ ] Moves: `examine -bot <id>`, `forward 999`, `moves`; game start from
      GameBot's message. Check that the number of half-moves matches the
      listing; if not, failed and retried.
- [ ] One game at a time, with pauses, saving each one (resumable by id). If
      GameBot warns of a block, stop with code 75.
- [ ] `chess_games` with `source='fics'`, `game_id` = GameBot id. Raw file
      per month (`chess/fics/<account>/YYYY/MM.<ext>`): decide the format
      when starting (GameBot's lines as they are and/or an assembled PGN).
- [ ] Count: rated games by time control from `finger <account>` versus the
      database.
- [ ] Documentation (README by scenario, DESARROLLO) and decide whether it
      goes into `sync --all`.
- First download: ~1155 games, estimated 2–3 h; afterwards, only the new
  ones.
- Before the first download, wait for Ludens' reply (F-030): he may provide
  the full PGN or the maximum pace for GameBot.

### F-030 · Per-move times for FICS games
- Status: split → F-031 · Created: 2026-12-13 · Origin: F-012
- Closed: 2026-12-14
- Reason: the website is back and its PGN has the time of each move
  (`%emt`); they are collected in F-031 together with the games, without
  going through GameBot. There is no longer any need to ask Ludens for them.

GameBot does not provide the time of each move (in the examine copy they
come out as 0:00); ficsgames.org did have them in its PGN. Options: the
website comes back, or ask Ludens for them. They would be added to the
F-029 games without requesting the moves again.

- 2026-12-13: email sent to Ludens (fics.ludens@gmail.com). He is asked
  whether the website will come back, whether he can provide the PGN of all
  the account's games with times (`%clk`) and, if not, whether they can be
  requested one by one through GameBot and at what pace. **Waiting for a
  reply.**
- 2026-12-13: Ludens' reply: the website was overloaded by AI crawlers; he
  has blocked data-centre IPs and restarted it. He suggests the website;
  GameBot, as an alternative with more work. He asks to be told if it fails
  again.
- 2026-12-14: the collector is explained to him (one request per year with
  pauses, its own User-Agent, only the account's games, GameBot as a
  fallback) and he replies. **No longer blocking**: work continues with
  F-031 and F-032.

### F-031 · FICS collector from ficsgames.org
- Status: implemented · Created: 2026-12-14 · Origin: F-029, F-030
- Closed: 2026-12-14 · Branch: `feature/F-031-fics-web` · Commit: `769b644`

Verified on 2026-12-13/14 (few requests, no mass downloads):
- Download per player and year: `GET /download/games?gametype=11&player=…&
  year=YYYY&month=0&movetimes=1` → zip with a single PGN. Only full years.
  2026: 2 games in 0.5 s; 2015: 176 games, 58 KB, 4 s.
- *Visitor gate*: without the `fv` cookie (any page sets it, without
  JavaScript or captcha, valid for 30 days) it answers 302 to the home page.
- PGN: `FICSGamesDBGameNo` (= GameBot id), Elo and RD, `TimeControl`,
  `WhiteClock`/`BlackClock`, `ECO`, `PlyCount`, `Result`, and `{[%emt
  H:MM:SS]}` after each move (time spent, not `%clk`). It includes unrated
  and lightning games. No bughouse (it is in another database).
- `Date`/`Time` = **start in the server's local time**: Eastern time since
  2014-12-05, Pacific before that (*About* page; checked with the server's
  `history`, which gives the end with a zone).
- No published limits or terms; robots.txt closes `/download/games` to
  agents. Discussed with Ludens (F-030).

Decided (2026-12-14): the website as the main source; GameBot only if the
website does not respond (F-032).
- [x] `fics user NAME`: checks it with `finger` over telnet and saves it in
      `~/.config/trail-harvest/fics-user` (0600); `FICS_USERNAME`, `--user`.
- [x] Years: from the current one backwards; a closed year already requested
      is not repeated. Going backwards stops when the database has as many
      rated games as `finger` (without bughouse); if `finger` fails, down to
      1999. `--full`: all of them. Pauses of 15–30 s between years, its own
      User-Agent, visitor cookie.
- [x] `chess_games` with `source='fics'`, `game_id` = `FICSGamesDBGameNo`;
      `played_at_utc` from server time; per-move times in the PGN (`%emt`)
      and in `raw_json`.
- [x] Raw: `chess/fics/<account>/YYYY/MM.pgn` per UTC month of start, the
      games as they arrive, sorted; only rewritten if it changes.
- [x] Count against `finger` (today 1152 blitz + 3 lightning rated).
- [x] Tests without network, README, DESARROLLO and decide whether it goes
      into `sync --all`.
- Done: `collectors/fics/` (web client with cookie and zip, telnet in *block
  mode* for `finger`, conversion with server time and `%emt`, years
  backwards with `years_done`, `year_fetched_at` and `oldest`),
  `common/chess.py` (`split_pgn`, `merge_pgn`). It goes into `sync --all`
  (and into the systemd service), last. 32 tests.
- Real test (2026-12-14): the website answered **429** after 11 years
  requested in ~5 min with 15–30 s pauses; they were raised to 45–90 s and
  `Retry-After` is respected (`4beeb22`). Done in three batches (one cut off
  by hand and another when the session closed; each continued where the
  previous one left off): 1160 games (2010-08 to 2026-03), 65 month files,
  16 years requested plus the current one; going backwards stopped at 2010
  when it matched `finger`: **1155 = 1155** rated (blitz 1152, lightning 3)
  + 5 unrated. All with as many per-move times as `PlyCount`. Second sync:
  nothing to request, 0 s.
- Found in the test: the website archives by year of **end**; 3 adjourned
  games have a start date in an earlier year (they go to the month of their
  start). The PGN arrives with CRLF (normalised to `\n`).

### F-032 · GameBot fallback when ficsgames.org does not respond
- Status: implemented · Created: 2026-12-14 · Origin: F-029
- Closed: 2026-12-14 · Branch: `feature/F-032-fics-gamebot` · Commit: `d7385cd`

If the website does not respond (retries exhausted), fetch through GameBot
(telnet, as a guest) only the new games, without per-move times, and
complete them with the website when it comes back. The GameBot protocol is
in F-012 and F-029.
- [x] Listing `history <account> -bot` + `next -bot` until the first one
      already saved; moves with `examine -bot`, `forward 999`, `moves`.
- [x] GameBot's epoch is shifted: +4 h in summer and +5 h in winter relative
      to UTC (it applies the Eastern zone twice). Checked on 2026-12-14 with
      the server's `history`.
- [x] Assembled PGN without `%emt`; mark the game as incomplete and replace
      it (database and file) when the website provides it with times.
- Done: `client.gamebot_new` (one session: `history -bot`/`next -bot`,
  `examine N` with the position on the page —`examine -bot <id>` does not
  exist: it asks for an integer—, `forward 999`, `moves`, `unexamine`),
  check of players and half-moves, `models.gamebot_pgn` (same header as the
  website) and the start from the `examine` message, which includes the
  zone. In the sync, only if the website exhausts the retries due to
  5xx/network, in a real sync and with games already saved; 3–8 s between
  games, at most 100. The run still ends with 75. When the website comes
  back, `db.replace_chess_games` and `merge_pgn` replace the GameBot ones. 10
  tests (`test_fics_gamebot.py`).
- Real test (2026-12-14): real transcripts of `history -bot`, `examine 1`,
  `moves` and of GameBot's errors (tests with the same format). The latest
  game (740237783) fetched through GameBot and compared with the website's:
  same 67 moves, same header and same UTC start. The full fallback (website
  down → GameBot → the website completes it) has only been tested with
  fakes: the website cannot be brought down on purpose.
- 2026-12-14, **tested end to end** on a copy of the data (database and
  `chess/fics`) without the 2 games from 2026, with the website unreachable
  only for the process (`HTTPS_PROXY` to a closed port; telnet does not go
  through the proxy, as with a firewall rule): 4 retries, GameBot fetches
  the 2 (`via='gamebot'`, correct start, no times), code 75. Without the
  proxy: the website replaces them (`Completadas (web): 2`, 53 and 67
  times), code 0, `2026/03.pgn` byte-for-byte identical to the original and
  PGN equal to the real data. It uncovered B-007.

### F-018 · Export the FIT track to GeoJSON/GPX
- Status: split → F-033, F-034, F-035 · Created: 2026-12-12 · Origin: conversation (FIT with GPS)
- Closed: 2026-12-14
- Reason: it belongs to a phase 2 of derived files. The track from the FIT
  moves to F-033; the unified activity record, to F-034; the unified archive
  of chess games, to F-035.

Checked that the FIT files contain the track (`record` messages with
`position_lat`/`position_long`). Generate a local GeoJSON/GPX, without
requesting anything from Garmin, to make it easier for the app to read.

### F-037 · GPLv3 license
- Status: implemented · Created: 2026-12-14 · Origin: conversation (GitHub repository)
- Closed: 2026-12-14 · Branch: `feature/F-037-licencia-gpl3` · Commit: `f6941e5`

GPLv2 was considered first; after *only* versus *or later* was explained,
the user chose GPLv3.
- [x] `LICENSE` with the official GPLv3 text (copy of
      `/usr/share/common-licenses/GPL-3`).
- [x] `pyproject.toml`: `license = "GPL-3.0-or-later"` and
      `license-files = ["LICENSE"]` (PEP 639; `setuptools>=77`). Checked by
      building the wheel: `License-Expression: GPL-3.0-or-later` and the
      `LICENSE` inside.
- [x] "License" section in README.md and README-en.md.
- No license headers in each source file (optional under the GPL).

### F-036 · Common base for consolidation (phase 2)
- Status: implemented · Created: 2026-12-14 · Origin: conversation (F-033, F-034, F-035) · Phase: 2
- Closed: 2026-12-14 · Branch: `feature/F-035-consolidate-ajedrez` · Commit: `e07f46c`

**Criterion (2026-12-14):** syncing downloads the providers' activities and
games and leaves them exactly as they arrive. Everything derived (generated
tracks, unified records, the single PGN) is **consolidation**: a separate
process that only reads the downloaded data (files and database) and writes
to its own directory. `sync` never reads or writes the consolidated data,
and consolidation never modifies the downloaded data or the database.

Reasons: a consolidation failure only breaks its own output, which is
deleted and regenerated without requesting anything from the providers
again; the downloaded data is the only thing that needs backing up; the
consolidation rules can change without touching `sync`.

Decided (2026-12-14):
- The consolidated data goes **inside `data_dir`**, in its own subdirectory
  that `sync` does not touch: by default **`<data_dir>/consolidate/`**. It
  can be changed from `config.toml` (top-level key; a relative path is taken
  relative to `data_dir`).
- It is launched with the **`consolidate`** subcommand, and the systemd
  service (F-023) runs it after `sync --all` so that it does not fall out of
  date.
- Regeneration: **by default, only what has changed** since the last
  consolidation; with **`--full`** everything is regenerated (same name as
  in `sync`). Useful after changing the rules or if the directory is
  deleted.
- The consolidated data refers to activities and games by **source + ID**,
  not by path, so that it does not break if `data_dir` is moved.
- Deliberate exception: Strava's `activity.gpx` is generated by `sync` from
  the streams (it is the only track file the API provides). It stays where
  it is.

- [x] Key in `config.toml`: `consolidate_dir` (top level). It cannot be the
      data folder or be inside `garmin/`, `strava/`, `chess/` or `logs/`
      (code 2).
- [x] How it knows what has changed: each file is generated in memory and
      compared with the existing one; it is only written (atomically) if it
      differs. It keeps no state (consolidation does not write to the
      database) and it also detects changes in the generation rules. For
      activities (F-034, one file per activity) we will need to see whether
      this is enough or something finer is needed.
- [x] Subcommand `python -m trail_harvest consolidate [--full] [--dry-run]
      [-v]`, with `--config`/`--data-dir` like `sync`. Read-only database;
      log in `logs/consolidate-*.log`.
- [x] systemd: `ExecStopPost` after `sync --all`, so that it also runs if
      any source fails.
- Real test (2026-12-14): `systemctl --user start trail-harvest.service` with the unit reloaded: `sync --all` (5 sources, code 0) and then `consolidate` through `ExecStopPost`: `chess.pgn` written with 2,781 games in `~/datos/trail-harvest/consolidate/`.

### F-035 · Unified archive of chess games (FICS + Lichess + Chess.com)
- Status: implemented · Created: 2026-12-14 · Origin: F-018 (conversation) · Phase: 2 · Depends on: F-036
- Closed: 2026-12-14 · Branch: `feature/F-035-consolidate-ajedrez` · Commit: `e07f46c`

Currently games are stored by provider, account and month in
`chess/<provider>/<account>/`. Generate a PGN with all the games, with
normalised headers (platform, UTC time, time control…). Independent of
F-033/F-034.

**Principle (2026-12-14, general in F-036):** syncing leaves the data exactly
as the providers give it; unification is a **separate process** that only
reads it (`chess_games` and the files in `chess/`) and generates a **new**
consolidated file, which is the one that gets used. It modifies neither the
files in `chess/<provider>/` nor the database; header normalisation is only
applied in the consolidated file.
- [x] Partitioning (2026-12-14): **a single PGN** with all the games, sorted
      by `played_at_utc`. Being a single file, when there are new or changed
      games it is **rewritten entirely** from `chess_games`; if there are no
      changes it is left alone (F-036 default), and with
      `consolidate --full` it is always rewritten. Volume as of 2026-12-14:
      2,780 games (FICS 1,160, Lichess 877, Chess.com 743, from 2010 to
      2026), ~6 MB of PGN. Splitting by year adds nothing at this volume; if
      it were ever needed, it would be added as an option.
- [x] Chess960 (2026-12-14): **in the same file, as they arrive**. The 8
      games (Chess.com, daily) already have `[Variant "Chess960"]`,
      `[SetUp "1"]` and `[FEN …]` with Shredder-FEN style castling
      (`GAga`). Checked with python-chess 2.0: all 8 are read in full (moves
      read = moves in the text, correct castling, the 5 checkmates confirmed
      on the final board) and the 2,780 games from the three sources are
      read without errors. Not tested with strict programs (old Scid or
      ChessBase, web viewers, chess.js): if any of them fails, an option to
      exclude them.
- [x] Headers (2026-12-14, when implementing): each game's headers **are
      not touched**; only the missing ones are added: `[Platform
      "lichess|chesscom|fics"]`, `[PlatformGameId]` (= `game_id`, to link
      with the database) and `[UTCDate]`/`[UTCTime]` from `played_at_utc`
      (only missing in FICS). `Site` is not changed: FICS has no URL in the
      database and in Lichess it is already the URL.
- [x] File: `<consolidate_dir>/chess.pgn`. Tested with a copy of the real
      database: 2,780 games, ~6 MB; python-chess reads them all without
      errors, with the 8 Chess960 ones, the four tags and in order.
- Real test (2026-12-14): a new Chess.com game (`live/189660407984`) came in with the sync and ended up at the end of `chess.pgn` with `Platform` and `PlatformGameId`. Total: 2,781 games (Chess.com 744, FICS 1,160, Lichess 877).

### F-038 · New items per source in the `sync --all` summary
- Status: implemented · Created: 2026-12-23 · Origin: conversation (log `all-2026-12-23.log`)
- Closed: 2026-12-23 · Branch: `feature/F-038-resumen-novedades` · Commit: `4d38636`

The final `sync --all` summary only showed the exit code
(`garmin   :   0  ok`), which read as "0 new items" even though the
2026-12-23 sync brought 2 activities and 30 games.
- [x] `cli.run_all` notes each source's last `sync_runs` id before launching
      it and, when it ends, reads the new row (`found`, `downloaded`,
      `failed`) read-only: `· N nuevas, M descargadas[, K fallidas]`.
      No changes to the collectors or the schema.
- [x] No new row (stopped by the lock or authentication) or no DB: only the
      code, as before. Reading the counts does not create the DB.
- [x] Tests in `tests/test_sync_all.py`; README and README-en.
- Real test (2026-12-23): `systemctl --user start trail-harvest.service`: `sync --all` (5 sources, code 0), no new items; the summary in `all-2026-12-23.log` shows `· 0 nuevas, 0 descargadas` for every source. Reading the real DB, the rows from the 13:18 sync give garmin 2/2, strava 2/0, lichess 9/9 and chesscom 21/21.

### F-040 · `verify`: read-only integrity check
- Status: implemented · Created: 2026-12-23 · Origin: external technical review
- Closed: 2026-12-23 · Branch: `feature/F-040-verify` · Commit: `5aa6035`

With no network and writing nothing: registered files that are missing or
have a different size or sha256, orphans, `done` without valid data,
inconsistent links or links whose original is not available, SQLite
integrity, games without PGN, DB versus the monthly files and `chess.pgn`
versus the DB.
- [x] `python -m trail_harvest verify [--source S…] [--quick] [--full]
      [--strict] [--json] [--report FILE] [-v]`.
- [x] Levels error, warning, info and expected; exit codes 0/1/2 (warnings →
      1 only with `--strict`).
- [x] Nothing written in the data folder: the DB opened as `immutable`
      (unless `-wal` has content or a sync is running), locks via
      `/proc/locks`, `--report` outside the data folder.
- Decided (2026-12-23): sha256 **by default**; `--quick` skips it.
- Done: `trail_harvest/verify.py`, subcommand in `cli.py`; 26 tests
  (`test_verify.py`); README (ES/EN) and DESARROLLO (`d5ffed4`).
- On the real data (2026-12-23, also with `--full --strict`): 0 errors and
  0 warnings; 4,171 files with sha256 (327 MiB) in 1.5 s, 868 links the
  current rules still create the same way, 2,813 games in their 98 monthly
  files; 1 info (the multisport activity with 2 Strava ones) and 987
  expected (866 linked, 121 `unavailable` formats). The data folder, the DB,
  its `-wal`/`-shm` and `logs/` are unchanged (size and date).
- Repairs, if they come, will be a separate command with `--dry-run`.

### F-041 · `backup`: consistent copy of the DB and manifest
- Status: implemented · Created: 2026-12-23 · Origin: external technical review
- Closed: 2026-12-23 · Branch: `feature/F-041-backup` · Commit: `9b1c0ee`

Without `trail-harvest.db` these are lost: the 866 linked Strava duplicates
(no files; Strava would have to be listed again and the links recomputed),
`sync_runs`, `first_seen_at`, attempts and errors. Rebuildable from disk:
chess (raw files) and Garmin and Strava exclusives (`summary.json`,
`activity.json`, files).
- [x] `python -m trail_harvest backup [--output PATH] [--dry-run]`: SQLite
      Backup API (valid with WAL and active writers), manifest with schema
      and software version, date and checksums, validation of the copy
      (`integrity_check`), atomic write and no secrets.
- [x] Document what can and cannot be rebuilt; evaluate `rebuild-index`
      and its limits.
- The current `.bak-*` copies are inside the data folder, on the same disk.
- Decided (2026-12-23): `backup` **always copies the database and the
  originals** (the goal is to keep what is in the sources); the destination
  is **mandatory** (`--output` or `backup_dir`, absolute path) and it warns
  if it is on the **same physical disk** (via `/sys/dev/block`, seeing
  through LVM). The computer has a single disk: a USB drive, NAS or another
  computer is needed.
- Done: `trail_harvest/backup.py` (snapshot with the Backup API —
  `immutable` if there is no `-wal` and the database does not change,
  otherwise with locks—, validation, incremental mirror that never deletes
  and keeps what it replaces in `versions/`, an original with a different
  sha256 never overwrites the good copy, manifest and `SHA256SUMS`,
  temporary folder renamed at the end, lock on the destination, 0600/0700
  permissions, `--dry-run`, codes 0/1/2/4/130), `backup_dir` in
  `config.py`. 23 tests (`test_backup.py`), restore included; README
  (scenario, restore and what can be recovered without a backup) and
  DESARROLLO (`2f844ea`).
- Dry-run with the real data (2026-12-23, read only): 4,304 originals
  (335 MB), **none with a sha256 different from the recorded one**, 1.3 s.
  The first real backup to another device is still pending.
  `rebuild-index` was not done (the 866 linked duplicates require querying
  Strava again).

### F-045 · Separate roadmap, TODO and history
- Status: implemented · Created: 2026-12-23 · Origin: conversation
- Closed: 2026-12-23 · Branch: `feature/F-045-roadmap-historial` · Commit: `1c3af92`

`TODO.md` had 1,127 lines, almost all of them closed entries, and did not
show what the application does or the order of what is pending.
- [x] `ROADMAP.md`: what the application does and will do, by area, with
      the status of each capability and its entries.
- [x] `TODO.md`: only what is open, in order of priority.
- [x] `docs/HISTORIAL.md`: the closed entries, moved as they were (only the
      heading goes up one level).
- [x] The same in English (`-en`) and the links in README and DESARROLLO.
- Decided (2026-12-23): history in a separate file, also in English.
- Checked with a script that the text of the 54 entries (47 closed and 7
  open) is complete in the new files.

### F-043 · `status`: read-only global status
- Status: implemented · Created: 2026-12-23 · Origin: external technical review
- Closed: 2026-12-23 · Branch: `feature/F-043-status` · Commit: `fee6bdd`

`python -m trail_harvest status [--json]`, local and fast: activities and
games per source, linked and exclusive, queue and errors, provisional games
(GameBot), last sync and last successful one with its duration,
consolidation status, disk usage and schema version. Costly checks only
behind options.
- [x] `python -m trail_harvest status [--source SOURCE…] [--json] [-v]`:
      database, sources, last runs (last, last successful, unfinished,
      running), history state and pace, `chess.pgn`, last backup (its
      `manifest.json`), space and "needs attention".
- [x] Read-only, like `verify`; no sha256: 0.3 s with the real data.
- Decided (2026-12-23): **exit code 0 whenever it can report** (2 without a
  database): `status` reports, it does not check; to check, `verify
  --strict`.
- Done: `trail_harvest/status.py`, subcommand in `cli.py`; 15 tests
  (`test_status.py`); README (ES/EN) and DESARROLLO (`d9eb8ea`).
- On the real data (2026-12-23): nothing needs attention; the five sources
  with their last sync successful, `chess.pgn` up to date (2,813 games), the
  backup on the test USB read from its manifest (4,305 files, no errors)
  and 410 MiB in total. With no `config.toml` on the machine, without
  `--config` it says "backup not configured". The data folder is unchanged.
- The 2 Strava activities of the multisport one are downloaded and also
  linked: `status` explains it under the table.

### F-046 · Getting started guide for anyone new to trail-harvest
- Status: implemented · Created: 2026-12-24 · Origin: conversation
- Closed: 2026-12-24 · Branch: `feature/F-046-guia-iniciacion` · Commit: `7660adf`

The README documents every command in depth, but there is no entry point
for someone who does not know what the application is.
- [x] `docs/GUIA.md`: what it does, first use step by step, cases it
      covers (Garmin, Strava, chess in a single PGN, automatic runs,
      backup, checking and recovery), PC versus cloud server, where the
      data ends up and what to do with each exit code.
- [x] `docs/GUIA-en.md`, and a link at the top of both READMEs.
- Approach: instructive without overwhelming; the full options are left
  to the README.
- Checked with `--help` that every option cited exists.
- Revised (2026-12-24, `b1414e9`): it is no longer assumed that Garmin sends
  the activities to Strava; each combination is explained.

### F-048 · Daily health data from Garmin (steps, heart rate, sleep…)
- Status: implemented · Created: 2026-12-24 · Origin: conversation
- Closed: 2026-12-24 · Branch: `feature/F-048-garmin-health` · Commit: `87c4960`

Fetch with the Personal API the daily data that are not activities: steps,
stress, daily summary, heart rate, sleep, Body Battery, HRV, SpO2, VO2 max,
fitness age, weight, hydration, food and heart rate zones.

Decided (2026-12-24):
- [x] Location: `<data-dir>/garmin/health/YYYY/MM/YYYY-MM-DD.json`, one file
      per day with Garmin's response as is for each type. Another brand
      would go in its own folder (`<source>/health/`).
- [x] Independent of the watch: every type is always requested; what it does
      not measure is recorded as "no data", not as an error. Unknown fields
      are kept and an empty response never replaces stored data.

Checked against the API (2026-12-24, read-only):
- **Garmin archives old heart rate samples**: with the API key they arrive
  (~700 per day, every 2 min) from about August 2026; before that, only the
  summary. They are not deleted: the mobile app shows them because it asks
  for them to be restored (`POST …/wellness/epoch/request/{date}`), a
  request the Personal API does not offer (404).
- Nor does it offer (404) the stress, respiration, movement or floors series.
- Steps and stress by range: 28 days work; one year gives HTTP 400.
- "No data" comes in several forms: 204, an empty list or `null` fields.

Tasks:
- [x] Index table by day and type (new migration), without health values.
- [x] Collector `garmin_health`, also in `sync --all`: newest to oldest; request the last few days again (late watch sync).
- [x] User-only permissions on `health/` (0700) and its files (0600).
- [x] `verify`, `backup` and `status` know the new files.
- [x] Archived detail: reloading the chart in the mobile app brings it back
      for 7 days and then it reaches the API; `--recheck` fetches it. Whole
      years are left for F-049.
- [x] Download the history available through the API: 4,153 days requested,
      2,774 with data, in about 7 h 35 min. The only failure (an HTTP 400 on
      one day's food) was solved by repeating it. `verify`: 0 errors, 0 warnings.
- [x] README and DESARROLLO: document the collector and schema v4; correct that the Personal API only documents activities.

### F-051 · Replica of the data in an S3 bucket
- Status: implemented · Created: 2026-12-26 · Origin: conversation
- Closed: 2026-12-30 · Branch: `feature/F-050-notificaciones` · Commit: `e098694`

Decided (2026-12-26): originals, database and consolidated files; `boto3` as
an optional dependency; automatic after each sync.
- [x] `s3` command, `[s3]` section and `trail-harvest-s3.service`.
- [x] Try it with the real bucket and install the unit (2026-12-30): first
      upload, 8,522 files and the database in about 2 min; the second, only its
      log. Restored into another folder: `verify` without errors and identical originals.

### F-053 · Notify when the S3 replica fails
- Status: implemented · Created: 2026-12-30 · Origin: F-051
- Closed: 2026-12-30 · Branch: `feature/F-053-aviso-fallo-s3` · Commit: `549ba6c`

If the upload keeps failing, the copy goes stale without anyone knowing.
Decided (2026-12-30): its own message, through the `[notify]` channels, only
on failure and with the reason.
- [x] `s3` notifies on failure; not with `--dry-run`, Ctrl+C or another replica running.
- [x] Try it with a real failure: non-existent bucket, 2026-12-30.
- [x] Merge into `main`.

### F-052 · Summary of what is new and of the totals in the notifications
- Status: implemented · Created: 2026-12-30 · Origin: conversation
- Closed: 2026-12-31 · Branch: `feature/F-052-resumen-en-avisos` · Commit: `f6d0f6b`

Besides how many new items there are, the message should say what they add up
to and the resulting totals. Decided (2026-12-30): totals and variation
instead of one line per game or activity; no health data, for privacy;
optional (`summary = true` in `[notify]`) and off by default.
- [x] Activities: number, distance and time, for the new ones and the total.
- [x] Chess: wins, losses and draws, and rating change per speed.
- [x] Merge into `main`, enable it and check a real notification: 2026-12-31,
      with one new game (no new activities yet).

### F-054 · Also notify the failures that go unnoticed today
- Status: implemented · Created: 2026-12-31 · Origin: audit (R-08)
- Closed: 2026-12-31 · Branch: `feature/F-054-avisos-en-silencio` · Commit: `2442a47`

Today only `sync` and `s3` notify. If `consolidate` fails or refuses, or if
`config.toml` is not valid, it only stays in the log. Nor is it noticed if
trail-harvest stops running.
- [x] Notify if `consolidate` fails.
- [x] Notify if the configuration is not valid, by the channels with credentials.
- [x] Remind in the notice that `verify` has not been run for more than 30 days
      (`verify_days`). It is not run by itself.
- Out of scope (user's decision): checking that trail-harvest runs and that
  notices themselves work.
- [x] Merge into `main`.

### F-055 · Data folder readable only by its user
- Status: implemented · Created: 2026-12-31 · Origin: audit (R-11)
- Closed: 2026-12-31 · Branch: `feature/F-055-carpeta-privada` · Commit: `e37aed0`

Health already uses `0600`, but tracks, the DB and logs depend on the `umask`:
with the usual one (022), other users of the computer can read them.
- [x] Create the data folder with `0700`.
- [x] Make `verify` check it. Existing folders are not changed automatically:
      `verify` warns and gives the command.
- [x] Merge into `main`.

### F-056 · Check the content of the S3 replica
- Status: implemented · Created: 2026-12-31 · Origin: audit (R-14)
- Closed: 2026-12-31 · Branch: `feature/F-056-verificar-s3` · Commit: `6b4abc0`

The replica trusts `index.json` and the size: it does not see an object
changed from outside with the same size.
- [x] On every replica, compare the ETag of the listing: one notice per change,
      and the good one is uploaded again. Logs cause no notices.
- [x] `s3 --verify`: download everything and check that it can be recovered.
- [x] Remind it in the notice after 180 days (`s3_verify_days`). It is not run
      by itself.
- [x] Merge into `main`.

### F-042 · Continuous integration (GitHub Actions)
- Status: discarded · Created: 2026-12-23 · Origin: external technical review
- Closed: 2026-12-31
- Reason: GitHub is a copy, not where the work is done. Instead,
  `scripts/check.sh` checks the same locally before merging (F-057).

pytest on the Python matrix allowed by `pyproject.toml`, Ruff (lint and
format), building and installing the wheel and a basic CLI test. Minimal
permissions, no secrets and no network to the providers. First, measure
the starting coverage (no imposed threshold). GitHub is a mirror updated by
hand (`origin` is the own server).

### F-058 · Notify when stored data does not match what the website says
- Status: implemented · Created: 2026-12-31 · Origin: conversation (B-022)
- Closed: 2026-12-31 · Branch: `feature/F-058-datos-distintos`, `feature/F-058-garmin-strava` · Commit: `653846d`, `51fb9dd`, `6b5ea2f`

A section of its own in the `sync` notification (Telegram and email), separate
from the failures. Decided (2026-12-31): it is sent even if there is nothing
new, only once per difference, and does not count as a failure. What is stored
is always kept.
- [x] Chess.com, Lichess and FICS games, only those requested again.
- [x] Chess.com: the monthly file must not change a stored game either.
- [x] Garmin and Strava: date, distance and duration, with a notice. The name and
      the sport are updated without one: they are corrected on the website. Each source is
      only compared with itself, linked or not. Health data is left out.
- [x] Merge into `main`.

### F-057 · Reproducible installation and published versions
- Status: implemented · Created: 2026-12-31 · Origin: audit (R-15)
- Closed: 2026-12-31 · Branch: `docs/changelog`, `feature/F-057-instalacion-y-comprobacion` · Commit: `49feff1`, `3d7c38d`

Dependencies only have a minimum version and there are no tags or releases.
The CI part is in F-042.
- [x] `constraints.txt`, with the tested versions of the dependencies.
- [x] Tags `v0.1.0` to `v0.7.0` on the commits of each stage, and
      `CHANGELOG-en.md`. Rule: `0.x.y`, `x` with a new feature or a schema
      change, `y` with fixes only.
- [x] Merge into `main` and publish `v0.8.0` (with its number in
      `pyproject.toml`) after a real run with everything together.
- [x] `scripts/check.sh`: linter, types and tests; with `--clean`, installing
      first in a new environment.

## Bugs

Found and fixed during development, before the commit indicated.

### B-001 · The dry-run created `-wal`/`-shm` files next to the database
- Closed: 2026-12-12 · Branch: `main` · Commit: `938fbed`
- Symptom: after a `--dry-run`, `trail-harvest.db-wal` and `-shm` appeared.
- Cause: in WAL mode, SQLite creates those files even with a read-only
  connection.
- Fix: open with `mode=ro&immutable=1` when there is no `-wal` (no writer is
  active).

### B-002 · An interrupted `--full` reported 0 new activities
- Closed: 2026-12-12 · Branch: `main` · Commit: `938fbed`
- Symptom: if the `--full` listing was cut off, the summary said `Nuevas: 0`
  even though pages had already been saved.
- Fix: `result.found` is updated after each page commit.

### B-003 · The log filter did not hide `Authorization: ApiKey …`
- Closed: 2026-12-12 · Branch: `main` · Commit: `938fbed`
- Cause: the pattern only covered `Bearer`.
- Fix: also redact `ApiKey …` and `api_key=` keys.

### B-004 · `BrokenPipeError` tracebacks with `sync … | head`
- Closed: 2026-12-12 · Branch: `main` · Commit: `938fbed`
- Fix: `logging.raiseExceptions = False`.

### B-005 · Each cooldown multiplied the pauses by 4 instead of 2
- Closed: 2026-12-12 · Branch: `main` · Commit: `017094b`
- Cause: after a cooldown, the first 429 of the new cycle slowed down again.
- Fix: each call slows down once for the first 429, plus once per cooldown.

### B-006 · Cooldowns counted as new blocks in the summary
- Closed: 2026-12-12 · Branch: `main` · Commit: `017094b`
- Fix: `slow_down(new_block=False)` in cooldowns.

### B-007 · The FICS log counted games completed by the website as new
- Closed: 2026-12-14 · Branch: `fix/B-007-fics-log-completadas` · Commit: `237018a`
- Symptom: when the website came back after the GameBot fallback, the year's
  log said `2026: 2 partidas, +2 nuevas` even though none were new (they
  were 2 completed ones; the summary did say `Nuevas encontradas : 0`).
- How to reproduce it: F-032's end-to-end test (website down, GameBot,
  website back).
- Cause: `_year` added the GameBot games to the `new` list before writing
  the log.
- Fix: they are passed to `_store` in a separate list; test in
  `test_fics_gamebot.py`.

### B-008 · False duplicate positive in the extended Strava → Garmin window
- Closed: 2026-12-23 · Branch: `fix/B-008-ventana-ampliada` · Commit: `cbc1aae`

- Symptom: a Strava activity recorded with a Garmin is linked to a
  different Garmin activity and is not downloaded.
- How to reproduce: Garmin only has a 5 min strength session at 18:30;
  Strava lists a 60 min `Ride` at 18:41 with `garmin_ping_<n>` (the Garmin
  ride is not in the DB yet: Garmin failed and `sync --all` carried on, or
  Strava was run first) → `find_garmin_duplicate` returns the strength one
  (`start_time`).
- Cause: with Garmin origin the window becomes ±15 min and the nearest
  candidate is accepted without checking duration, type or whether there is
  another candidate. A wrong link is permanent: `relink` only reviews
  exclusives with a folder. The real data has 8 strength → indoor cycling
  pairs less than 15 min apart (linked correctly today via
  `garmin_push_<id>`).
- Fix: outside the strong rules (same second; ±60 s with the same
  duration), the extended window requires the same sport family
  (`sport_family`: swimming, rowing/kayak, cycling, running, walking,
  strength) and that it is the only Garmin activity in the window;
  otherwise the Strava one is downloaded. 30 tests in
  `test_strava_sync.py` (26 from the family table with the real types);
  README and DESARROLLO (`317f2a3`). With the copy of the real DB: the 868
  links come out the same and no exclusive changes. No real activity was
  affected: the 6 links that used the window are swims with no other
  candidate.

### B-009 · Linked to a Garmin activity whose original was never downloaded
- Closed: 2026-12-23 · Branch: `fix/B-009-enlace-sin-original` · Commit: `16344a9`

- Symptom: the Strava activity stays `done` without being downloaded even
  though the Garmin one was never downloaded: no copy is left.
- How to reproduce: Garmin in `error` with 5 attempts (out of the queue) or
  `pending` → `find_garmin_duplicate` returns it anyway (by time or by
  `external_id`).
- Cause: `db.find_by_id` and `db.find_near_start` do not look at `status`
  or `files`.
- Fix: `find_garmin_duplicate` only accepts a Garmin activity that is
  `done` with an original (`original_zip`/`fit`/`gpx`/`tcx`) `done` in
  `files` (`db.has_done_file`). Otherwise the Strava one is downloaded and
  `relink` links it once the original arrives. If the `external_id` names a
  Garmin activity without its original, no other one is searched by time.
  4 tests (`test_strava_sync.py`, `test_strava_relink.py`); README and
  DESARROLLO (`a8ec326`). With the copy of the real DB: the 868 links come
  out the same and none of the 334 exclusives changes.

### B-010 · `consolidate` replaces a valid `chess.pgn` with an empty one
- Closed: 2026-12-23 · Branch: `fix/B-010-consolidate-vacio` · Commit: `c60a8ee`

- Symptom: `chess.pgn` becomes 0 bytes and the command exits with code 0.
- How to reproduce: valid `chess.pgn` and an empty DB, a schema v2 DB
  (without `chess_games`) or a v3 DB without games (e.g. restored from an
  old copy) → `consolidate`.
- Cause: `consolidate_chess` only skips the file if there are no games
  **and** it does not exist; if it exists, `write_if_changed` rewrites it.
  There is no protection against a large drop in the number of games
  either, and a corrupt DB (`sqlite3.DatabaseError`) ends in a traceback.
- Fix: `consolidate` counts the games in the existing file
  (`PlatformGameId`, or `Event` if it is foreign) and refuses to replace it
  with one that has fewer (code 1, the file is kept), also with `--full`
  and in dry-run; `--allow-shrink` allows a legitimate drop. An unreadable
  database ends in code 1 without a traceback. 9 tests in
  `test_consolidate.py`; README and DESARROLLO (`18fb1f2`). Checked that
  the real `chess.pgn` carries one `PlatformGameId` per game (2,813).

### B-011 · An error in a single data type stops all Garmin health data
- Closed: 2026-12-29 · Branch: `fix/B-011-salud-error-por-tipo` · Commit: `522cd27`

- Symptom: since 2026-12-27, `garmin-health` ends with code 75 and saves
  nothing: no sleep, heart rate or steps.
- How to reproduce: one type always answers 5xx. Real case:
  `nutrition-service` returns HTTP 500 for any date, including those it used
  to answer with no data; the other types tried answer fine.
- Cause: 403 and 4xx errors were already handled per type, but once the
  retries of a 5xx ran out `RetriesExhaustedError` escaped from `Fetcher` and
  stopped the run before saving the day.
- Fix: that type stays pending, is not requested again during the run, and
  the rest continues. It stops if 3 in a row go down with no answer in
  between, or if Garmin rate-limits. The `sync` summary, and so the
  notification, names the pending types. No type is excluded (user's
  decision). 5 tests.

### B-012 · The summary calls almost complete health days "failed"
- Closed: 2026-12-29 · Branch: `fix/B-012-texto-resumen-salud` · Commit: `2c21f16`

- Symptom: the `sync` notification says «3 nuevas, 3 descargadas, 8
  fallidas», as if 8 days were missing; they only lack nutrition (B-011).
- Cause: the text is the one for activities and games, which are downloaded
  or fail as a whole. `garmin-health` counts days, which can be partial.
- Fix: only for `garmin-health`, «3 días nuevos, 8 días incompletos (falta:
  food)», in the `sync` summary, the notification and `status`. The counts
  in the database do not change.

### B-013 · `s3` replaces the replica's DB with one holding less data
- Closed: 2026-12-30 · Branch: `fix/B-013-replica-bd-reducida` · Commit: `0f99aba`

- Symptom: the replica's DB ends up with less data, the command exits with
  code 0 and no notification is sent.
- How to reproduce it: a good replica; then an empty or recreated local DB,
  with the current schema → `s3`.
- Cause: `validate_db` only checks that the DB is sound and has the expected
  schema. `_replicate` does not compare its counts with those of the last
  upload.
- Fix: `index.json` stores the counts of the uploaded DB per table and source;
  if any drops, neither the DB nor files already uploaded are replaced, only
  new ones are uploaded, the code is 1 and the notification (F-053) says what
  is missing. `files` (it drops when downloading again), `sync_runs` and
  `sync_state` do not count. With an index without counts, the bucket's DB is
  compared instead. `--allow-shrink` allows a legitimate reduction, as in
  `consolidate` (B-010). 9 tests. Checked by reading the real bucket, without
  writing to it: the real DB passes and a copy with 7 games fewer is refused,
  with its notification sent through Telegram.
- Out of scope for trail-harvest (decided 2026-12-30): managing the bucket
  (versioning, lifecycle policy, storage class). That belongs to whoever
  administers it.

### B-014 · The incremental listing misses old activities uploaded late
- Closed: 2026-12-31 · Branch: `fix/B-014-actividades-subidas-tarde` · Commit: `da44a51`

- Symptom: an activity older than the last known one is not downloaded, and
  nothing says so.
- How to reproduce it: sync; then upload an older activity to Garmin or Strava
  (a watch that syncs late, an import) → `sync` finds 0 new ones. `sync
  --full` does bring it.
- Cause: without `--full`, both the Garmin and the Strava listing stop at the
  first known activity.
- Fix: Garmin and Strava look again at the 30 days before the last known
  activity (`OverlapWindow`), and stop when leaving that window even if they do
  not know the activity. They count from the last known one, not from today.
  With a longer delay `--full` is still needed; it is in the README. 9 new
  tests.

### B-015 · The copied DB may refer to files that are not in the copy
- Closed: 2026-12-31 · Branch: `fix/B-015-B-016-copias-completas` · Commit: `b6df970`

- Symptom: `backup` and `s3` exit with code 0, but their DB records a file
  that was not copied. The next copy fixes it.
- How to reproduce it: have `sync` record a file between the plan and the DB
  snapshot.
- Cause: the file plan is made before the snapshot, and `sync` shares no lock
  with the copies.
- Fix: `backup` and `s3` copy the DB first, read the sha256 from it and then
  look at the files. What arrives halfway may be extra in the copy, but the
  copied DB refers to nothing that is missing. 2 new tests.

### B-016 · `backup` and `s3` do not report a missing recorded original
- Closed: 2026-12-31 · Branch: `fix/B-015-B-016-copias-completas` · Commit: `b6df970`

- Symptom: a file the DB considers downloaded is missing on disk and the copy
  exits with code 0. `verify` does detect it, but does not run by itself.
- How to reproduce it: delete a recorded original → `backup` or `s3`.
- Cause: the plan walks the disk and does not compare it with the list of
  recorded files.
- Fix: `backup` and `s3` compare the disk with everything the DB refers to
  (also the monthly chess files), name what is missing, say whether the copy
  has it and exit with code 1. Everything else is still copied. 4 new tests.

### B-017 · A bad Chess.com response replaces the good monthly file
- Closed: 2026-12-31 · Branch: `fix/B-017-respuesta-mala-chesscom` · Commit: `d4fd7b5`

- Symptom: the raw file of the month ends up unreadable or empty. The games
  are still in the DB. If the month comes back empty, the code is 0.
- How to reproduce it: an already downloaded month that answers HTTP 200 with
  HTML, or with `{"games":[]}`.
- Cause: `_store` writes the response without checking that it can be read and
  loses no games.
- Fix: a response that is unreadable, or lacks a game the file already had,
  does not replace it: it counts as a failure (code 1) and the month is
  retried. Any new games it brings do go into the DB. 6 new tests.

### B-018 · Strava is taken as a Garmin duplicate without comparing the sport
- Closed: 2026-12-31 · Branch: `fix/B-018-deporte-distinto` · Commit: `4021337`

- Symptom: two different activities that start at the same time are linked,
  and the Strava one is not downloaded. No real case is known.
- How to reproduce it: a run in Garmin and a ride in Strava, with starts less
  than 2 s apart, or 60 s if the duration is similar or unknown.
- Cause: only the ±15 min window requires the same sport (B-008).
- Review (2026-12-31): of the 322, 321 are the same sport and the other one is
  tennis/`other` with equal start, duration and distance. All correct.
- Fix: two known sports of different families are never linked by time, not
  even with the same second; the Strava one is downloaded. Nothing changes for
  `external_id`. 7 new tests.

### B-019 · `s3` uploads the DB even if a local file could not be read
- Closed: 2026-12-31 · Branch: `fix/B-019-B-020-copias-fallos` · Commit: `e6fe389`

- Symptom: the DB in the bucket refers to a file that is not there. The code
  is 1 and it is notified.
- How to reproduce it: a read error on an original that is not yet in the
  bucket.
- Cause: a local `OSError` does not stop the replica, unlike an S3 error; it
  contradicts the guarantee written in `s3.py`.
- Also: if the file could not be read when making the plan, `backup` and `s3`
  stopped completely and copied nothing.
- Fix: an unreadable file is named, the copy says whether it has it, everything
  else is copied (the DB included, as in B-016) and the code is 1. The guarantee
  written in `s3.py` is corrected. 3 new tests.

### B-020 · A full disk can leave the `backup` mirror without a file
- Closed: 2026-12-31 · Branch: `fix/B-019-B-020-copias-fallos` · Commit: `e6fe389`

- Symptom: a file is missing from `files/` and `sha256sum -c` fails. The
  previous version is in `versions/` and the next copy fixes it.
- How to reproduce it: have the disk fill up while replacing a file that has
  changed.
- Cause: the previous version is moved before the new one is written; the
  README says a full disk leaves nothing half done.
- Fix: the previous version is copied to `versions/` instead of moved, and the
  new file replaces it in one step. 1 new test.

### B-021 · An old health day with no answer is never requested again
- Closed: 2026-12-31 · Branch: `fix/B-021-salud-no-disponible` · Commit: `bf8aa53`

- Symptom: a value stays as `no_data` or `unavailable` even if Garmin has it.
  `--recheck` solves it; what is already stored is protected.
- How to reproduce it: have Garmin answer empty or 403 for an old day, and
  answer correctly later.
- Cause: settled days are not reviewed, whatever the reason the value is
  missing.
- Fix: what was denied (`unavailable`, 403) is requested again once Garmin gives
  access to that type, after what is pending and within `--limit`. What came
  back empty (`no_data`) is still final (decided 2026-12-31): it is not an
  error, and the real days are from before having the watch (2015–2019). 1 new
  test.

### B-022 · FICS: the file and the DB may have different moves
- Closed: 2026-12-31 · Branch: `fix/B-022-fics-jugadas` · Commit: `e2e4e76`

- Symptom: the monthly PGN has the new version of a game and the DB, the
  previous one. `verify` does not see it.
- How to reproduce it: have ficsgames.org return the same game with other
  moves.
- Cause: `merge_pgn` replaces by identifier and the DB ignores known games;
  `verify` only compares identifiers.
- Fix: the stored version prevails, in the DB and in the file, with a warning in
  the log (decided 2026-12-31); GameBot ones are still replaced by the website
  ones. `verify` compares the content (`chess.raw_differs`). 2 new tests. The
  Telegram and email notice, in F-058.

### B-023 · Two collectors at once cannot create or migrate the DB
- Closed: 2026-12-31 · Branch: `fix/B-023-crear-bd-a-la-vez` · Commit: `6756768`

- Symptom: one fails with "table activities already exists". No data is
  damaged, and `sync --all` is not affected because it runs in order.
- How to reproduce it: launch two collectors by hand on a new DB or one with
  an earlier schema.
- Cause: each collector has its own lock, and `migrate` reads the version
  before opening the transaction.
- Also: `database is locked` when switching to WAL at the same time.
- Fix: `BEGIN IMMEDIATE` and reading the version again inside; the switch to WAL
  is retried. With four processes at once, from 42 failures in 60 attempts to 0
  in 240. 3 new tests.

### B-024 · A damaged chess file replaces the good one in the copies
- Closed: 2027-01-01 · Branch: `fix/B-024-ajedrez-copias` · Commit: `d9a6808`

- Symptom: `s3` and `backup` copy a damaged monthly chess file over the good
  one, with code 0 and no notice. The games are still in the DB; the good file
  stays in `versions/` and, if the bucket has versioning, in the bucket.
- How to reproduce: a correct copy; empty or cut a file in `chess/` → `s3` or
  `backup`. `verify` does see it, but it does not run on its own.
- Cause: those files change with every game and have no sha256 in the DB, so
  the damage looks like a normal change. B-013 only protected the DB.
- Fix: before copying it, it is checked that it has the games the DB assigns
  to it (for FICS, also their PGN). If not, the good one is kept, it is named
  on every copy until it is fixed and the code is 1. 33 new tests.
